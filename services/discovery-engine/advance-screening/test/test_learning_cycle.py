"""Software-only cycle/failure proofs on disposable SQL, not model quality."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from test_training import human_label

from advance_screening.events import digest, encode
from advance_screening.learning_bridge import LearningBridge
from advance_screening.learning_cycle import LearningCycle
from advance_screening.learning_quality import compare
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.trainer import Trainer
from advance_screening.training import TrainingService
from advance_screening.training_protocol import OWNER, read, write
from advance_screening.worker import presence


def setup_cycle(
    repository: Repository, root: Path, *, waiting: bool = False
) -> tuple[LearningCycle, dict[str, Any]]:
    for positive in (True, False):
        for index in range(9):
            human_label(repository, f"cycle-{positive}-{index}", positive)
    if waiting:
        human_label(repository, "operator-waiting", True, decide=False)
    for name in ("requests", "results"):
        (root / name).mkdir()
        write(root / name / "owner.json", {"owner": OWNER})
    baseline = {
        "model": "Qwen/Qwen3-8B",
        "model_ref": "original",
        "schema_version": "QWEN3_SITE_V3",
    }
    raw = encode(baseline)
    release = root / "release.json"
    release.write_bytes(raw)
    presence(
        repository, "worker", "software", model_info={"bundle_digest": digest(raw)}
    )
    service = TrainingService(repository.engine)
    service.request(
        actor="test-operator",
        idempotency_key="software-test",
        expected_corpus_digest=service.status()["labels"]["digest"],
    )
    job = service.claim("software-trainer")
    assert job is not None
    return (
        LearningCycle(
            repository,
            LearningBridge(root / "requests", root / "results"),
            release,
            digest(raw),
        ),
        job,
    )


def prepared(cycle: LearningCycle, job: dict[str, Any]) -> dict[str, Any]:
    assert cycle.advance(job) is False  # durable hold committed, no native request yet
    assert not (cycle.bridge.requests / (job["job_id"] + ".json")).exists()
    assert cycle.advance(job) is False
    frozen = read(cycle.bridge.requests / (job["job_id"] + ".json"))
    old: list[dict[str, Any]] = []
    new: list[dict[str, Any]] = []
    for row in frozen["records"]:
        if row["split"] != "HOLDOUT":
            continue
        expected = row["label"] == "SUBJECT_MATCH"
        old.append(
            {
                "decision_id": row["decision_id"],
                "matches_policy": not expected,
                "relevance_score": 0 if expected else 100,
            }
        )
        new.append(
            {
                "decision_id": row["decision_id"],
                "matches_policy": expected,
                "relevance_score": 100 if expected else 0,
            }
        )
    with cycle.repository.engine.connect() as connection:
        sha = connection.execute(
            text("SELECT plan_digest FROM stage_training_cycle")
        ).scalar_one()
    value: dict[str, Any] = {
        "owner": OWNER,
        "job_id": job["job_id"],
        "plan_digest": sha,
        "state": "PREPARED",
        "adapter_sha256": "a" * 64,
        "engine_inference_verified": True,
        "holdout_evaluated": True,
        "baseline_answers": old,
        "candidate_answers": new,
    }
    write(cycle.bridge.results / (job["job_id"] + ".json"), value)
    return value


def test_invalid_prepared_proof_durably_requests_rollback(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_ASC_LORA_VALIDATION_CONFIRMED", "true")
    cycle, job = setup_cycle(repository, tmp_path)
    receipt = prepared(cycle, job)
    receipt["engine_inference_verified"] = False
    result = cycle.bridge.results / (job["job_id"] + ".json")
    write(result, receipt)
    assert not cycle.advance(job)
    assert (cycle.bridge.requests / (job["job_id"] + ".rollback.json")).exists()
    # A stale or erroneous commit cannot override durable compensation.
    receipt.update(state="COMMITTED")
    write(result, receipt)
    assert not cycle.advance(job)
    receipt.update(state="ROLLED_BACK", baseline_restored=True)
    write(result, receipt)
    assert cycle.advance(job)
    assert cycle.service.job(job["job_id"])["reason"] == (
        "ASC_TRAINING_COMPONENT_PROOF_INVALID"
    )


def test_unknown_native_state_durably_holds_queue_until_restoration(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    receipt = prepared(cycle, job)
    result = cycle.bridge.results / (job["job_id"] + ".json")
    write(result, {**receipt, "state": "DONE"})
    assert not cycle.advance(job)
    assert (cycle.bridge.requests / (job["job_id"] + ".rollback.json")).exists()
    assert Queue(repository.engine).claim("ordinary-work") is None
    assert cycle.service.job(job["job_id"])["state"] != "SUCCEEDED"
    write(result, {**receipt, "state": "ROLLED_BACK", "baseline_restored": True})
    assert cycle.advance(job)
    assert cycle.service.job(job["job_id"])["reason"] == (
        "ASC_TRAINING_COMPONENT_STATE_INVALID"
    )
    assert not repository.processing()["processing_requested"]


def test_component_error_survives_coordinator_restart_in_status(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    receipt = prepared(cycle, job)
    receipt["plan_digest"] = "sha256:" + "0" * 64
    write(cycle.bridge.results / (job["job_id"] + ".json"), receipt)
    trainer = Trainer(repository)
    trainer.cycle, trainer.active_job = cycle, job
    assert not trainer.once()
    # A new API/service object sees the persisted safe cause, not a heartbeat
    # that the generic outer role loop can replace on the next tick.
    status = TrainingService(repository.engine).status()["training"]
    assert status["cycle"]["reason"] == "ASC_TRAINING_BRIDGE_RESULT_MISMATCH"
    assert status["active"]
    assert Queue(repository.engine).claim("ordinary-work") is None


def test_improved_candidate_still_rolls_back_until_todo_confirmation(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    before = repository.processes.overview()["processes"]
    receipt = prepared(cycle, job)
    assert Queue(repository.engine).claim("must-not-run") is None
    assert repository.processing()["activation_blocker"] == "ASC_TRAINING_QUEUE_HELD"
    assert cycle.advance(job) is False
    assert (cycle.bridge.requests / (job["job_id"] + ".rollback.json")).is_file()
    receipt.update(
        state="ROLLED_BACK",
        baseline_restored=True,
        reason="ASC_LORA_REAL_VALIDATION_PENDING",
    )
    write(cycle.bridge.results / (job["job_id"] + ".json"), receipt)
    assert cycle.advance(job)
    assert cycle.service.job(job["job_id"])["state"] == "BLOCKED"
    assert repository.processes.overview()["processes"] == before
    assert repository.processing()["processing_requested"] is False
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_model_selection")
            ).scalar_one()
            == 0
        )


def test_confirmed_cycle_selects_exact_release_without_resuming_paused_queue(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_ASC_LORA_VALIDATION_CONFIRMED", "true")
    cycle, job = setup_cycle(repository, tmp_path)
    receipt = prepared(cycle, job)
    assert cycle.advance(job) is False
    assert (cycle.bridge.requests / (job["job_id"] + ".commit.json")).exists()
    with repository.engine.connect() as connection:
        selected = (
            connection.execute(text("SELECT release,digest FROM stage_model_selection"))
            .mappings()
            .one()
        )
    assert digest(encode(selected["release"])) == selected["digest"]
    assert selected["release"]["adapter_sha256"] == receipt["adapter_sha256"]
    receipt.update(state="COMMITTED")
    write(cycle.bridge.results / (job["job_id"] + ".json"), receipt)
    assert cycle.advance(job)
    assert cycle.service.job(job["job_id"])["state"] == "SUCCEEDED"
    assert repository.processing()["processing_requested"] is False


def test_orphan_cycle_requires_rollback_receipt_before_releasing_hold(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    receipt = prepared(cycle, job)
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_training_job SET state='FAILED'"))
    assert cycle.recover() is False
    assert Queue(repository.engine).claim("must-not-run") is None
    receipt.update(state="ROLLED_BACK", baseline_restored=True)
    write(cycle.bridge.results / (job["job_id"] + ".json"), receipt)
    assert cycle.recover()
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT phase FROM stage_training_cycle")
            ).scalar_one()
            == "ROLLED_BACK"
        )


def test_new_release_drains_operator_waiting_before_ordinary_inputs(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from runtime_fixtures import command, context

    from advance_screening.events import COMMAND_TOPIC
    from advance_screening.model_input import model_request

    monkeypatch.setenv("AELEV_ASC_LORA_VALIDATION_CONFIRMED", "true")
    cycle, job = setup_cycle(repository, tmp_path, waiting=True)
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("ordinary-after", context()))
    receipt = prepared(cycle, job)
    assert cycle.advance(job) is False
    receipt.update(state="COMMITTED")
    write(cycle.bridge.results / (job["job_id"] + ".json"), receipt)
    assert cycle.advance(job) is False
    with repository.engine.connect() as connection:
        sha = connection.execute(
            text("SELECT digest FROM stage_model_selection")
        ).scalar_one()
    review = queue.claim("software-recheck", sha)
    assert review is not None and review.job_id == "operator-waiting"
    result = {
        "documents": [{"request": model_request(review.context), "response": None}],
        "model_ref": "software-recheck",
        "bundle_digest": sha,
    }
    assert queue.complete(review, "REVIEW", result, None)
    assert queue.claim("still-held", sha) is None
    assert cycle.advance(job)
    ordinary = queue.claim("ordinary-worker", sha)
    assert ordinary is not None and ordinary.job_id == "ordinary-after"
    assert repository.processing()["processing_requested"] is False


def test_no_admission_for_equal_quality_regression_or_missing_paired_sites(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    result = prepared(cycle, job)
    plan = read(cycle.bridge.requests / (job["job_id"] + ".json"))
    assert compare(
        plan["records"], result["baseline_answers"], result["candidate_answers"]
    )["improved"]
    assert not compare(
        plan["records"], result["candidate_answers"], result["candidate_answers"]
    )["improved"]
    wrong = copy.deepcopy(result["candidate_answers"])
    wrong[0]["relevance_score"] = 0 if wrong[0]["matches_policy"] else 100
    with pytest.raises(ValueError, match="HOLDOUT_ANSWER_INVALID"):
        compare(plan["records"], result["baseline_answers"], wrong)
    wrong[0]["matches_policy"] = not wrong[0]["matches_policy"]
    assert not compare(plan["records"], result["baseline_answers"], wrong)["improved"]
    with pytest.raises(ValueError, match="PAIRED_HOLDOUT"):
        compare(plan["records"], result["baseline_answers"], wrong[1:])


def test_automatic_request_requires_500_new_service_local_decisions(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = TrainingService(repository.engine)
    corpus: dict[str, Any] = {
        "records": [{"decision_id": str(index)} for index in range(499)],
        "blocker": None,
        "digest": digest(b"software-corpus"),
    }

    def fake_corpus(_: Any) -> dict[str, Any]:
        return corpus

    monkeypatch.setattr(service, "corpus", fake_corpus)
    submit = Mock()
    monkeypatch.setattr(service, "request", submit)
    assert service.automatic_request() is False
    corpus["records"].append({"decision_id": "499"})
    assert service.automatic_request()
    assert submit.call_args.kwargs["forced"] is False
