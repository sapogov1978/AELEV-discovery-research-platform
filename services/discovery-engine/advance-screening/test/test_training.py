"""Real candidate fitting on synthetic human labels, never a quality admission."""

import copy
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest.mock import Mock

import pytest
from runtime_fixtures import command, context
from sqlalchemy import text

from advance_screening.events import COMMAND_TOPIC, digest
from advance_screening.handoff import site_identity
from advance_screening.model_input import model_request
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.review import OperatorReview
from advance_screening.trainer import Trainer
from advance_screening.training import TrainingConflict, TrainingService
from advance_screening.training_corpus import TrainingBlocked, build_corpus
from advance_screening.worker import presence


def human_label(
    repository: Repository,
    name: str,
    positive: bool,
    *,
    reason: str | None = None,
    decide: bool = True,
) -> None:
    words = (
        "science research public reports"
        if positive
        else "casino poker roulette gambling"
    )
    tokens = words.split()
    body = " ".join(
        f"{tokens[index % 4]} document{name}token{index}" for index in range(32)
    )
    material = context(body=body)
    material["url"] = material["original_url"] = f"https://{name.lower()}.example/"
    material["material_digest"] = digest(body.encode())
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command(name, material))
    lease = queue.claim("test-worker")
    assert lease is not None and lease.job_id == name
    result = {
        "documents": [{"request": model_request(material), "response": None}],
        "model_ref": "software-fixture",
        "bundle_digest": digest(b"fixture"),
    }
    assert queue.complete(lease, "REVIEW", result, None)
    if not decide:
        return
    OperatorReview(repository.engine).decide(
        name,
        action="ACCEPT" if positive else "REJECT",
        reason=reason or ("SUBJECT_MATCH" if positive else "SUBJECT_MISMATCH"),
        comment="synthetic human label",
        expected_attempt=lease.attempt,
        actor="test-operator",
        idempotency_key="decision-" + name,
    )


def labels(repository: Repository) -> list[dict[str, Any]]:
    for positive in (True, False):
        for index in range(3):
            human_label(repository, f"{positive}-{index}", positive)
    with repository.engine.connect() as connection:
        return TrainingService.corpus(connection)["records"]


def test_empty_training_is_audited_and_blocked_without_touching_processing(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    status = service.status()
    requested = service.request(
        actor="operator",
        idempotency_key="empty",
        expected_corpus_digest=status["labels"]["digest"],
    )
    assert requested["state"] == "PENDING" and requested["forced"] is True
    assert Trainer(repository).once()
    current = service.job(requested["job_id"])
    assert (
        current["state"] == "BLOCKED" and current["reason"] == "ASC_TRAINING_NO_LABELS"
    )
    assert repository.processing()["processing_requested"] is False
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_training_artifact")
            ).scalar_one()
            == 0
        )


def test_concurrent_identical_requests_keep_one_training_job(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    expected = service.status()["labels"]["digest"]

    def request(_: int) -> dict[str, Any]:
        return service.request(
            actor="operator", idempotency_key="same", expected_corpus_digest=expected
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = list(executor.map(request, range(2)))
    assert jobs[0]["job_id"] == jobs[1]["job_id"]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_training_job")
            ).scalar_one()
            == 1
        )


def test_request_has_one_frozen_corpus_idempotency_and_a_single_active_job(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    labels(repository)
    human_label(repository, "new-label", True, decide=False)
    snapshot = service.status()["labels"]
    first = service.request(
        actor="operator",
        idempotency_key="one",
        expected_corpus_digest=snapshot["digest"],
    )
    assert (
        service.request(
            actor="operator",
            idempotency_key="one",
            expected_corpus_digest=snapshot["digest"],
        )
        == first
    )
    with pytest.raises(TrainingConflict, match="ALREADY_ACTIVE"):
        service.request(
            actor="operator",
            idempotency_key="two",
            expected_corpus_digest=snapshot["digest"],
        )
    with pytest.raises(TrainingConflict, match="IDEMPOTENCY"):
        service.request(
            actor="other-operator",
            idempotency_key="one",
            expected_corpus_digest=snapshot["digest"],
        )
    OperatorReview(repository.engine).decide(
        "new-label",
        action="ACCEPT",
        reason="SUBJECT_MATCH",
        comment="synthetic human label",
        expected_attempt=1,
        actor="test-operator",
        idempotency_key="decision-new-label",
    )
    with repository.engine.connect() as connection:
        corpus = connection.execute(
            text("SELECT corpus FROM stage_training_job WHERE job_id=:id"),
            {"id": first["job_id"]},
        ).scalar_one()
    assert len(corpus["records"]) == 6
    assert service.status()["labels"]["eligible_count"] == 7


def test_only_effective_human_thematic_labels_enter_training(
    repository: Repository,
) -> None:
    human_label(repository, "accepted", True)
    human_label(repository, "rejected", False)
    human_label(repository, "technical", False, reason="TECHNICAL")
    human_label(repository, "legal", False, reason="LEGAL")
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("machine", context()))
    lease = queue.claim("worker")
    assert lease is not None
    assert queue.complete(lease, "REJECT", {}, None)
    summary = TrainingService(repository.engine).status()["labels"]
    assert summary["operator_decisions_total"] == 2
    assert summary["eligible_count"] == 2
    assert summary["positive_count"] == summary["negative_count"] == 1
    with repository.engine.connect() as connection:
        records = TrainingService.corpus(connection)["records"]
    for record in records:
        expected = site_identity(f"https://{record['job_id']}.example/")
        assert (record["site_id"], record["site_url"]) == expected


def test_own_earlier_binary_prompts_keep_labels_and_full_site_material(
    repository: Repository,
) -> None:
    from advance_screening.binary_profile import SYSTEM as BINARY
    from advance_screening.confidence_profile import SYSTEM as CONFIDENCE
    from advance_screening.events import encode
    from advance_screening.relevance_profile import SYSTEM as CURRENT

    human_label(repository, "retained-site", True)
    with repository.engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT context,result FROM stage_job WHERE job_id='retained-site'"
                )
            )
            .mappings()
            .one()
        )
    source = {
        "unit": "SITE",
        "site_url": row["context"]["url"],
        "policy": model_request(row["context"])["profile"],
        "documents": [
            {"url": row["context"]["url"], "text": "retained source material " * 20},
            {
                "url": row["context"]["url"] + "section",
                "text": "additional source material " * 20,
            },
        ],
    }
    for system in (BINARY, CONFIDENCE, CURRENT):
        captured = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": encode(source).decode()},
            ]
        }
        result = {**row["result"], "request": captured}
        with repository.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE stage_job SET result=CAST(:result AS jsonb) "
                    "WHERE job_id='retained-site'"
                ),
                {"result": encode(result).decode()},
            )
        with repository.engine.connect() as connection:
            corpus = TrainingService.corpus(connection)
            preserved = connection.execute(
                text(
                    "SELECT result->'request' FROM stage_job "
                    "WHERE job_id='retained-site'"
                )
            ).scalar_one()
        assert corpus["eligible_count"] == 1 and corpus["positive_count"] == 1
        assert corpus["records"][0]["training_messages"][0]["content"] == CURRENT
        assert (
            "additional source material"
            in corpus["records"][0]["request"]["document"]["text"]
        )
        assert preserved == captured


def test_corpus_bounds_block_without_fetching_or_silently_truncating_labels(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    import advance_screening.training as training

    human_label(repository, "bounded-positive", True)
    human_label(repository, "bounded-negative", False)
    for setting in ("MAX_TRAINING_RECORDS", "MAX_CORPUS_BYTES"):
        with monkeypatch.context() as limited:
            limited.setattr(training, setting, 1)
            with repository.engine.connect() as connection:
                corpus = TrainingService.corpus(connection)
            assert corpus["records"] == []
            assert corpus["operator_decisions_total"] == 2
            assert corpus["eligible_count"] is None
            assert corpus["blocker"] == "ASC_TRAINING_CORPUS_LIMIT"


def test_freshness_fences_do_not_allow_stale_corpus_or_expired_writer(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    old = service.status()["labels"]["digest"]
    human_label(repository, "late", True)
    with pytest.raises(TrainingConflict, match="CORPUS_CHANGED"):
        service.request(
            actor="operator", idempotency_key="stale", expected_corpus_digest=old
        )
    service.request(
        actor="operator",
        idempotency_key="current",
        expected_corpus_digest=service.status()["labels"]["digest"],
    )
    first = service.claim("first")
    assert first is not None
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_training_job SET lease_until=now()-interval '1 second'")
        )
    second = service.claim("second")
    assert second is not None and second["attempt"] == first["attempt"] + 1
    assert not service.heartbeat(first)
    assert not service.finish(first, state="BLOCKED", reason="OLD_WRITER")
    assert service.finish(second, state="BLOCKED", reason="CURRENT_WRITER")


def test_family_grouping_prevents_duplicate_leakage(
    repository: Repository,
) -> None:
    rows = labels(repository)
    duplicate = {**copy.deepcopy(rows[0]), "decision_id": str(uuid.uuid4())}
    grouped = build_corpus([*rows, duplicate], lambda: None)
    same = [
        row
        for row in grouped["records"]
        if row["content_digest"] == duplicate["content_digest"]
    ]
    assert (
        len({row["source_family_id"] for row in same})
        == len({row["split"] for row in same})
        == 1
    )
    duplicate["label"] = (
        "SUBJECT_MISMATCH" if duplicate["label"] == "SUBJECT_MATCH" else "SUBJECT_MATCH"
    )
    with pytest.raises(TrainingBlocked, match="CONFLICTING"):
        build_corpus([*rows, duplicate], lambda: None)


def test_model_status_distinguishes_missing_unknown_and_different_live_versions(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    assert service.status()["model"]["status"] == "UNAVAILABLE"
    presence(repository, "worker", "one", "ASC_MODEL_NOT_CONFIGURED")
    assert service.status()["model"]["status"] == "MISSING"
    info = {
        "version": "fixture",
        "bundle_digest": digest(b"one"),
        "training_record_count": None,
        "admission_status": "APPROVED",
    }
    presence(repository, "worker", "one", model_ref="fixture", model_info=info)
    assert service.status()["model"]["info"]["training_record_count"] is None
    presence(
        repository,
        "worker",
        "two",
        model_ref="other",
        model_info={**info, "bundle_digest": digest(b"two")},
    )
    assert service.status()["model"]["blocker"] == "ASC_MODEL_VERSIONS_CONFLICT"


def test_blocked_runtime_keeps_model_identity_without_granting_readiness(
    repository: Repository,
) -> None:
    service = TrainingService(repository.engine)
    info = {
        "name": "Qwen/Qwen3-8B",
        "version": "Qwen/Qwen3-8B@fixture",
        "quantization": "Q4_K_M",
        "bundle_digest": digest(b"one"),
        "admission_status": "STAND_HEURISTIC",
        "training_record_count": 0,
    }
    blocker = "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE"
    presence(repository, "worker", "one", blocker, "fixture", info)
    assert service.status()["model"] == {
        "status": "BLOCKED",
        "blocker": blocker,
        "info": info,
    }
    assert repository.processing()["processing_enabled"] is False
    presence(repository, "worker", "two", model_ref="fixture", model_info=info)
    assert service.status()["model"]["info"] == info
    assert service.status()["model"]["status"] == "BLOCKED"
    presence(
        repository,
        "worker",
        "two",
        model_ref="other",
        model_info={**info, "bundle_digest": digest(b"other")},
    )
    assert service.status()["model"]["info"] is None
    presence(repository, "worker", "two", "ASC_MODEL_ADMISSION_INVALID")
    assert service.status()["model"]["info"] is None
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE stage_runtime_status SET heartbeat_at=now()-interval '1 minute'"
            )
        )
    assert service.status()["model"] == {
        "status": "UNAVAILABLE",
        "blocker": "ASC_WORKER_UNAVAILABLE",
        "info": None,
    }


def test_training_never_accepts_foreign_or_unknown_label_ownership(
    repository: Repository,
) -> None:
    rows = labels(repository)
    assert all(row["label_owner"] == "advance-screening" for row in rows)
    for owner in (None, "base-screening", "deep-screening"):
        foreign = copy.deepcopy(rows)
        foreign[0]["label_owner"] = owner
        with pytest.raises(TrainingBlocked, match="FOREIGN_LABEL_OWNER"):
            build_corpus(foreign, lambda: None)
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_identity SET owner='foreign'"))
    with (
        repository.engine.connect() as connection,
        pytest.raises(ValueError, match="FOREIGN_LABEL_OWNER"),
    ):
        TrainingService.corpus(connection)


def test_training_api_is_authorized_bounded_and_idempotent(
    repository: Repository,
) -> None:
    from fastapi.testclient import TestClient

    from advance_screening.api import create_app
    from advance_screening.auth import OperatorIdentity

    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(repository, auth, issuer="https://identity.invalid", client_id="own")
    )
    headers = {"Authorization": "Bearer opaque", "Idempotency-Key": "request"}
    assert browser.get("/model/status").status_code == 401
    status = browser.get("/model/status", headers=headers).json()
    body = {"expected_corpus_digest": status["labels"]["digest"]}
    auth.authenticate.return_value = OperatorIdentity("reader", frozenset())
    assert (
        browser.post("/model/training", headers=headers, json=body).status_code == 403
    )
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    repository.mode = "PREVIEW"
    try:
        assert (
            browser.post("/model/training", headers=headers, json=body).status_code
            == 409
        )
    finally:
        repository.mode = "SERVICE"
    assert browser.post("/model/training", json=body).status_code == 401
    first = browser.post(
        "/model/training", headers={"Authorization": "Bearer opaque"}, json=body
    )
    assert first.status_code == 202
    with repository.engine.connect() as connection:
        key = connection.execute(
            text("SELECT idempotency_key FROM stage_training_job")
        ).scalar_one()
    assert uuid.UUID(key).version == 4
    headers["Idempotency-Key"] = key
    assert (
        browser.post("/model/training", headers=headers, json=body).json()["job_id"]
        == first.json()["job_id"]
    )
    assert (
        browser.post(
            "/model/training",
            headers=headers,
            json={"expected_corpus_digest": "sha256:" + "b" * 64},
        ).status_code
        == 409
    )
    assert (
        browser.post(
            "/model/training", headers={"Authorization": "Bearer opaque"}, json=body
        ).status_code
        == 409
    )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_training_job")
            ).scalar_one()
            == 1
        )
    assert browser.get("/model/training/unknown", headers=headers).status_code == 404


def test_concurrent_headerless_training_keeps_one_active_job(
    repository: Repository,
) -> None:
    from fastapi.testclient import TestClient

    from advance_screening.api import create_app
    from advance_screening.auth import OperatorIdentity

    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(repository, auth, issuer="https://identity.invalid", client_id="own")
    )
    body = {
        "expected_corpus_digest": TrainingService(repository.engine).status()["labels"][
            "digest"
        ]
    }
    barrier = Barrier(2)

    def submit(_number: int) -> int:
        barrier.wait(timeout=10)
        return browser.post(
            "/model/training", headers={"Authorization": "Bearer opaque"}, json=body
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [202, 409]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_training_job")
            ).scalar_one()
            == 1
        )
