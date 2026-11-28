"""Real owner persistence across uncertain compute dispatch; no live inference."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
from admission_fixtures import RELEASE, configure
from sqlalchemy import text
from test_pipeline_contracts import accepted_event

from deep_screening.compute_journal import BLOCKER, Submission
from deep_screening.contracts import digest, encode
from deep_screening.model_connector import ModelConnector, ModelConnectorError
from deep_screening.research import INSTRUCTION_DIGEST
from deep_screening.storage import Lease, Repository


def leased(repository: Repository) -> tuple[Lease, Submission]:
    # This low-level journal fixture also runs before policy projection existed.
    # The current worker v2 fixture exercises its required subject separately.
    assert repository.ingest(accepted_event())
    repository.command(
        "worker",
        "RESUME",
        repository.desired_state("worker")[1],
        "synthetic-test-operator",
        "Disposable journal regression",
    )
    lease = repository.claim("worker-before-crash")
    assert lease is not None
    return lease, Submission(
        repository.engine, lease.job_id, lease.attempt, lease.worker_id, RELEASE
    )


def request() -> bytes:
    return encode(
        {
            "schema_version": 1,
            "owner": "deep-screening",
            "task": "SENSOR_SURFACE",
            "request_id": "one:attempt-1",
            "release_digest": RELEASE,
            "input": {},
        }
    )


def stored(repository: Repository) -> dict[str, object]:
    with repository.engine.connect() as connection:
        return dict(
            connection.execute(text("SELECT * FROM deep_compute_submission"))
            .mappings()
            .one()
        )


@pytest.mark.parametrize("response_received", [False, True])
def test_expired_dispatch_remains_held_after_worker_replacement(
    repository: Repository,
    response_received: bool,
) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    if response_received:
        submission.received({"output": {"decision": "REVIEW"}})
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
        )
    assert repository.claim("new-worker") is None
    assert repository.claim("another-worker") is None
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT state,error_code,attempt FROM deep_job")
        ).one()
        assert tuple(row) == ("REVIEW", BLOCKER, lease.attempt)
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )
    record = stored(repository)
    assert record["state"] == "UNKNOWN"
    assert bytes(cast(bytes, record["request_body"])) == request()
    assert record["request_digest"] == digest(request())
    assert (record["response_body"] is not None) is response_received


def test_unknown_outcome_is_not_a_retry(repository: Repository) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    repository.fail(lease, "DSS_MODEL_UNREACHABLE")
    assert repository.claim("new-worker") is None
    assert stored(repository)["state"] == "UNKNOWN"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 1
        )


def test_one_attempt_cannot_be_dispatched_twice(repository: Repository) -> None:
    _lease, submission = leased(repository)
    submission.before_send(request())
    with pytest.raises(ValueError, match=BLOCKER):
        submission.before_send(request())


def test_stale_worker_cannot_dispatch(repository: Repository) -> None:
    _lease, submission = leased(repository)
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        replace(submission, worker_id="stale").before_send(request())
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_submission")
            ).scalar_one()
            == 0
        )


def test_proven_pre_http_identity_rejection_permits_a_new_attempt(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    lease, submission = leased(repository)
    connector = ModelConnector(
        "http://127.0.0.1:1", RELEASE, 2, 30, submission=submission
    )
    monkeypatch.setattr(ModelConnector, "status", Mock(return_value={"state": "READY"}))
    monkeypatch.setattr(
        ModelConnector,
        "_request",
        Mock(side_effect=ModelConnectorError("DSS_MODEL_PEER_IDENTITY_REJECTED")),
    )
    with pytest.raises(ModelConnectorError, match="PEER_IDENTITY_REJECTED"):
        connector.infer("one:attempt-1", {"instruction_digest": INSTRUCTION_DIGEST})
    assert stored(repository)["state"] == "NOT_SENT"
    repository.fail(lease, "DSS_MODEL_PEER_IDENTITY_REJECTED")
    retried = repository.claim("new-worker")
    assert retried is not None and retried.attempt == lease.attempt + 1


def test_result_and_dispatch_completion_are_one_transaction(
    repository: Repository,
) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    submission.received({"output": {"decision": "REVIEW"}})
    with pytest.raises(KeyError):
        repository.complete(
            lease,
            {"decision": "REVIEW"},
            coverage={},
            model_release_digest=RELEASE,
            instruction_digest=INSTRUCTION_DIGEST,
        )
    assert stored(repository)["state"] == "RECEIVED"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT state FROM deep_job")).scalar_one()
            == "RUNNING"
        )
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )
    repository.complete(
        lease,
        {"decision": "REVIEW", "candidates": [], "unknown_scope": "Unproved"},
        coverage={},
        model_release_digest=RELEASE,
        instruction_digest=INSTRUCTION_DIGEST,
    )
    assert stored(repository)["state"] == "COMPLETED"


def test_sending_is_not_proof_of_a_completed_result(repository: Repository) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    with pytest.raises(ValueError, match=BLOCKER):
        repository.complete(
            lease,
            {"decision": "REVIEW", "candidates": [], "unknown_scope": "Unproved"},
            coverage={},
            model_release_digest=RELEASE,
            instruction_digest=INSTRUCTION_DIGEST,
        )
    assert stored(repository)["state"] == "SENDING"


def test_dispatched_request_cannot_be_rewritten(repository: Repository) -> None:
    _lease, submission = leased(repository)
    submission.before_send(request())
    with (
        pytest.raises(Exception, match="COMPUTE_SUBMISSION_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(
            text("UPDATE deep_compute_submission SET request_body='corrupted'::bytea")
        )
    assert bytes(cast(bytes, stored(repository)["request_body"])) == request()


def test_domain_guidance_cannot_clear_an_unknown_dispatch(
    repository: Repository,
) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    repository.fail(lease, "DSS_MODEL_UNREACHABLE")
    with repository.engine.connect() as connection:
        revision = cast(
            int, connection.execute(text("SELECT revision FROM deep_job")).scalar_one()
        )
    with pytest.raises(ValueError, match=BLOCKER):
        repository.operator_decide(
            lease.job_id,
            {},
            expected_revision=revision,
            actor_id="synthetic-test-operator",
            idempotency_key="not-a-compute-reconciliation",
        )
    assert stored(repository)["state"] == "UNKNOWN"


@pytest.mark.parametrize(
    "action",
    [
        "DELETE FROM deep_compute_submission",
        "UPDATE deep_compute_submission SET release_digest='sha256:'||repeat('b',64)",
    ],
)
def test_submission_history_is_immutable(repository: Repository, action: str) -> None:
    _lease, submission = leased(repository)
    submission.before_send(request())
    with (
        pytest.raises(Exception, match="COMPUTE_SUBMISSION_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text(action))
    assert stored(repository)["state"] == "SENDING"
