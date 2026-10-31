"""Operator abstentions, release-priority reassessment and immutable decisions."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest.mock import Mock

import pytest
from runtime_fixtures import command, context
from sqlalchemy import text
from test_owned_runtime import assessment_result

from advance_screening.events import COMMAND_TOPIC, digest
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.review import OperatorReview, ReviewConflict
from advance_screening.training import TrainingService
from advance_screening.worker import presence


@pytest.mark.parametrize(
    "blocker",
    [
        None,
        "ASC_MODEL_NOT_CONFIGURED",
        "ASC_QWEN_HOST_STOPPED",
        "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE",
    ],
)
def test_first_own_human_labels_do_not_require_or_invent_model_decisions(
    repository: Repository,
    blocker: str | None,
) -> None:
    queue = Queue(repository.engine)
    for name in ("first-accept", "first-reject"):
        queue.accept(COMMAND_TOPIC, "", command(name, context()))
    assert TrainingService(repository.engine).status()["labels"]["eligible_count"] == 0
    review = OperatorReview(repository.engine)
    if blocker is not None:
        presence(repository, "worker", "own-worker", blocker)
    for name, action, reason in (
        ("first-accept", "ACCEPT", "SUBJECT_MATCH"),
        ("first-reject", "REJECT", "SUBJECT_MISMATCH"),
    ):
        result = review.decide(
            name,
            action=action,
            reason=reason,
            expected_attempt=0,
            actor="operator",
            comment="own original text",
            idempotency_key=name,
        )
        assert (
            review.decide(
                name,
                action=action,
                reason=reason,
                expected_attempt=0,
                actor="operator",
                comment="own original text",
                idempotency_key=name,
            )
            == result
        )
        job = repository.details(name)
        assert job["attempt"] == 0 and job["assessments"] == []
        assert job["result"]["model_ref"] is None
        assert job["result"]["documents"][0]["response"] is None
    labels = TrainingService(repository.engine).status()["labels"]
    assert labels["eligible_count"] == 2
    assert labels["positive_count"] == labels["negative_count"] == 1
    assert repository.processing()["processing_requested"] is False
    with repository.engine.connect() as connection:
        raw = connection.execute(text("SELECT payload FROM stage_outbox")).scalar_one()
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_assessment")
            ).scalar_one()
            == 0
        )
    assert json.loads(raw)["data"]["admission_basis"] == "OPERATOR_ACCEPT"


def abstain(repository: Repository, job: str = "review") -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command(job, context()))
    lease = queue.claim("worker", digest(b"first"))
    assert lease is not None
    assert queue.complete(lease, "REVIEW", assessment_result(), None)


def test_intake_excludes_unfinished_withdrawals_but_keeps_both_human_decisions(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    presence(repository, "worker", "own-worker", "ASC_MODEL_NOT_CONFIGURED")
    for job, action, reason in (
        ("manual-accept", "ACCEPT", "SUBJECT_MATCH"),
        ("manual-reject", "REJECT", "TECHNICAL"),
    ):
        queue.accept(COMMAND_TOPIC, "", command(job, context()))
        OperatorReview(repository.engine).decide(
            job,
            action=action,
            reason=reason,
            expected_attempt=0,
            actor="operator",
            comment="",
            idempotency_key=job,
        )
    queue.accept(COMMAND_TOPIC, "", command("pending", context()))
    for index in range(30):
        job = f"withdrawn-{index}"
        queue.accept(COMMAND_TOPIC, "", command(job, context()))
        queue.accept(COMMAND_TOPIC, "", command(job, context(), action="CANCEL"))
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_outbox SET published_at=now()"))
    value: Any = repository.jobs()
    assert value["intake"] == {"received_jobs": 3, "withdrawn_unfinished_jobs": 30}
    assert sum(row["count"] for row in value["counts"]) == 33
    assert value["queue"] == {"depth": 1, "operator_required": 0}
    assert value["outcomes"]["accepted"] == value["outcomes"]["rejected"] == 1
    assert value["handoffs"] == {"published_jobs": 1}
    assert value["activity"]["processed_jobs"] == 2
    assert repository.jobs(selection="cancelled")["filtered_total"] == 30
    assert repository.jobs(search="not-present.invalid")["intake"] == value["intake"]
    queue.accept(
        COMMAND_TOPIC, "", command("manual-accept", context(), action="CANCEL")
    )
    assert repository.jobs()["intake"] == value["intake"]
    assert repository.jobs()["activity"]["processed_jobs"] == 2  # type: ignore[index]
    assert repository.details("manual-accept")["operator_decisions"]
    assert repository.details("manual-reject")["operator_decisions"]


def test_abstention_is_not_a_handoff_completion_or_technical_failure(
    repository: Repository,
) -> None:
    abstain(repository)
    value: Any = repository.jobs()
    assert value["queue"] == {"depth": 0, "operator_required": 1}
    assert value["handoffs"] == {"published_jobs": 0}
    assert value["activity"]["processed_jobs"] == 0
    assert repository.jobs(selection="operator")["filtered_total"] == 1
    assert repository.jobs(active_only=True)["filtered_total"] == 0
    assert repository.details("review")["state"] == "OPERATOR_REVIEW"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM stage_outbox")).scalar_one()
            == 0
        )
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("review", context(), action="CANCEL"))
    assert repository.jobs()["activity"]["processed_jobs"] == 0  # type: ignore[index]
    assert repository.jobs(selection="operator")["filtered_total"] == 0


def test_new_release_reassesses_operator_jobs_first_once_and_keeps_history(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    abstain(repository)
    queue.accept(COMMAND_TOPIC, "", command("ordinary", context()))
    same = queue.claim("worker", digest(b"first"))
    assert same is not None and same.job_id == "ordinary"
    assert queue.complete(same, "REJECT", assessment_result(), None)
    queue.accept(COMMAND_TOPIC, "", command("older-input", context()))
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE stage_job SET created_at=now()-interval '1 day' "
                "WHERE job_id='older-input'"
            )
        )
    newer = queue.claim("worker", digest(b"second"))
    assert newer is not None and newer.job_id == "review"
    assert queue.complete(newer, "REVIEW", assessment_result("second"), None)
    ordinary = queue.claim("worker", digest(b"second"))
    assert ordinary is not None and ordinary.job_id == "older-input"
    assert queue.complete(ordinary, "REJECT", assessment_result("second"), None)
    assert queue.claim("worker", digest(b"second")) is None
    assert queue.claim("worker", digest(b"first")) is None
    assert len(repository.details("review")["assessments"]) == 2
    third = queue.claim("worker", digest(b"third"))
    assert third is not None
    assert queue.complete(third, "REJECT", assessment_result("third"), None)
    value: Any = repository.jobs()
    assert value["queue"]["operator_required"] == 0
    assert value["activity"]["processed_jobs"] == 3
    assert len(repository.details("review")["assessments"]) == 3


@pytest.mark.parametrize("reason", ["SUBJECT_MATCH", "SUBJECT_MISMATCH", "TECHNICAL"])
def test_operator_decision_is_atomic_idempotent_and_fences_a_running_model(
    repository: Repository, reason: str
) -> None:
    abstain(repository)
    queue = Queue(repository.engine)
    lease = queue.claim("worker", digest(b"second"))
    assert lease is not None
    action = "ACCEPT" if reason == "SUBJECT_MATCH" else "REJECT"
    service = OperatorReview(repository.engine)
    arguments = {
        "action": action,
        "reason": reason,
        "comment": "reviewed original",
        "expected_attempt": lease.attempt,
        "actor": "operator",
        "idempotency_key": str(uuid.uuid4()),
    }
    response = service.decide("review", **arguments)  # type: ignore[arg-type]
    assert service.decide("review", **arguments) == response  # type: ignore[arg-type]
    assert not queue.complete(lease, "REJECT", assessment_result("second"), None)
    assert queue.claim("worker", digest(b"third")) is None
    detail = repository.details("review")
    assert len(detail["operator_decisions"]) == 1
    assert detail["result"]["operator_decision"]["reason"] == reason
    with repository.engine.connect() as connection:
        raw = connection.execute(
            text("SELECT payload FROM stage_outbox")
        ).scalar_one_or_none()
    if action == "ACCEPT":
        assert raw is not None
        data = json.loads(bytes(raw))["data"]
        assert data["admission_basis"] == "OPERATOR_ACCEPT"
        assert data["operator_relevance_decision_id"] == response["decision_id"]
    else:
        assert raw is None
    if reason == "TECHNICAL":
        assert detail["result"]["route"] == "SKIP"
        assert detail["result"]["skip_category"] == "TECHNICAL"
    with pytest.raises(ReviewConflict):
        service.decide("review", **{**arguments, "comment": "different"})  # type: ignore[arg-type]


def test_stale_operator_snapshot_cannot_override_a_new_assessment(
    repository: Repository,
) -> None:
    abstain(repository)
    queue = Queue(repository.engine)
    assert queue.claim("worker", digest(b"second")) is not None
    with pytest.raises(ReviewConflict):
        OperatorReview(repository.engine).decide(
            "review",
            action="REJECT",
            reason="TECHNICAL",
            comment="",
            expected_attempt=1,
            actor="operator",
            idempotency_key="stale",
        )


def test_new_release_can_retry_an_unresolved_review_after_technical_failures(
    repository: Repository,
) -> None:
    abstain(repository)
    queue = Queue(repository.engine)
    for _ in range(3):
        lease = queue.claim("worker", digest(b"second"))
        assert lease is not None
        queue.fail(lease, "ASC_MATERIAL_OR_INFERENCE_INVALID")
        with repository.engine.begin() as connection:
            connection.execute(text("UPDATE stage_job SET available_at=now()"))
    assert repository.details("review")["state"] == "FAILED"
    assert repository.jobs()["queue"] == {"depth": 0, "operator_required": 1}
    assert queue.claim("worker", digest(b"second")) is None
    newer = queue.claim("worker", digest(b"third"))
    assert newer is not None
    assert repository.details("review")["failure_count"] == 0
    assert queue.complete(newer, "REJECT", assessment_result("third"), None)
    assert len(repository.details("review")["assessments"]) == 5


def test_operator_endpoint_requires_auth_and_audits_exact_attempt(
    repository: Repository,
) -> None:
    from fastapi.testclient import TestClient

    from advance_screening.api import create_app
    from advance_screening.auth import OperatorIdentity

    abstain(repository)
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(repository, auth, issuer="https://id.invalid", client_id="own")
    )
    path = "/jobs/review/decision"
    body = {"action": "REJECT", "reason": "SUBJECT_MISMATCH", "expected_attempt": 1}
    headers = {"Authorization": "Bearer opaque", "Idempotency-Key": "test"}
    assert browser.post(path, json=body).status_code == 401
    first = browser.post(path, headers={"Authorization": "Bearer opaque"}, json=body)
    assert first.status_code == 200
    with repository.engine.connect() as connection:
        key = connection.execute(
            text("SELECT idempotency_key FROM stage_operator_decision")
        ).scalar_one()
    assert uuid.UUID(key).version == 4
    headers["Idempotency-Key"] = key
    assert browser.post(path, headers=headers, json=body).json() == first.json()
    assert (
        browser.post(
            path, headers=headers, json={**body, "comment": "changed"}
        ).status_code
        == 409
    )
    assert (
        browser.post(
            path, headers={"Authorization": "Bearer opaque"}, json=body
        ).status_code
        == 409
    )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_operator_decision")
            ).scalar_one()
            == 1
        )
    assert (
        browser.post(
            path, headers={**headers, "Idempotency-Key": "other"}, json=body
        ).status_code
        == 409
    )
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("initial", context()))
    assert browser.get("/jobs/initial/evidence").status_code == 401
    assert (
        browser.get("/jobs/initial/evidence", headers=headers).json()[
            "initial_review_request"
        ]
        is not None
    )
    presence(repository, "worker", "first-model", "ASC_MODEL_NOT_CONFIGURED")
    evidence = browser.get("/jobs/initial/evidence", headers=headers).json()
    assert evidence["initial_review_request"]["document"]["text"].strip()
    assert evidence["result"] is None and evidence["attempt"] == 0
    initial_body = {**body, "expected_attempt": 0}
    initial_headers = {"Authorization": "Bearer opaque"}
    assert (
        browser.post(
            "/jobs/initial/decision", headers=initial_headers, json=initial_body
        ).status_code
        == 200
    )
    assert (
        browser.get("/jobs/initial/evidence", headers=headers).json()[
            "initial_review_request"
        ]
        is None
    )


def test_concurrent_headerless_accept_publishes_only_one_intent(
    repository: Repository,
) -> None:
    from fastapi.testclient import TestClient

    from advance_screening.api import create_app
    from advance_screening.auth import OperatorIdentity

    abstain(repository)
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(repository, auth, issuer="https://id.invalid", client_id="own")
    )
    barrier = Barrier(2)

    def submit(_number: int) -> int:
        barrier.wait(timeout=10)
        return browser.post(
            "/jobs/review/decision",
            headers={"Authorization": "Bearer opaque"},
            json={"action": "ACCEPT", "reason": "SUBJECT_MATCH", "expected_attempt": 1},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [200, 409]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_operator_decision")
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(text("SELECT count(*) FROM stage_outbox")).scalar_one()
            == 1
        )
