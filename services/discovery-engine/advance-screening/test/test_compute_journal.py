"""Real PostgreSQL dispatch fencing; synthetic transport, no model quality claim."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest
from runtime_fixtures import command, context
from sqlalchemy import text

from advance_screening.compute_journal import BLOCKER, Submission
from advance_screening.compute_provider import ProviderClient, ProviderFailure
from advance_screening.events import COMMAND_TOPIC, digest, encode
from advance_screening.queue import Lease, Queue
from advance_screening.repository import Repository
from advance_screening.review import OperatorReview, ReviewConflict

RELEASE = "sha256:" + "a" * 64


def leased(repository: Repository) -> tuple[Queue, Lease, Submission]:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "one", command("one", context()))
    lease = queue.claim("worker-before-crash", RELEASE)
    assert lease is not None
    submission = Submission(
        repository.engine,
        lease.job_id,
        lease.generation,
        lease.attempt,
        lease.worker_id,
        RELEASE,
    )
    return queue, lease, submission


def request() -> bytes:
    return encode(
        {
            "schema_version": 1,
            "owner": "advance-screening",
            "task": "SITE_RELEVANCE",
            "request_id": "one:attempt-1",
            "release_digest": RELEASE,
            "input": {},
        }
    )


def stored(repository: Repository) -> dict[str, Any]:
    with repository.engine.connect() as connection:
        return dict(
            connection.execute(text("SELECT * FROM stage_compute_submission"))
            .mappings()
            .one()
        )


@pytest.mark.parametrize("response_received", [False, True])
def test_expired_dispatch_is_held_across_new_worker_and_release(
    repository: Repository,
    response_received: bool,
) -> None:
    _queue, lease, submission = leased(repository)
    submission.before_send(request())
    if response_received:
        submission.received({"output": {"outcome": "REVIEW"}})
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_job SET lease_until=now()-interval '1 second'")
        )
    recovered = Queue(repository.engine)
    assert recovered.claim("worker-after-crash", "sha256:" + "b" * 64) is None
    assert recovered.claim("worker-after-crash", RELEASE) is None
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT state,error_code,attempt,failure_count FROM stage_job")
        ).one()
        assert tuple(row) == ("OPERATOR_REVIEW", BLOCKER, lease.attempt, 0)
        assert (
            connection.execute(text("SELECT count(*) FROM stage_outbox")).scalar_one()
            == 0
        )
    record = stored(repository)
    assert record["state"] == "UNKNOWN"
    assert bytes(record["request_body"]) == request()
    assert record["request_digest"] == digest(request())
    assert (record["response_body"] is not None) is response_received


def test_transport_unknown_does_not_consume_retry_budget(
    repository: Repository,
) -> None:
    queue, lease, submission = leased(repository)
    submission.before_send(request())
    queue.fail(lease, "ASC_COMPUTE_UNREACHABLE")
    assert Queue(repository.engine).claim("new-worker", RELEASE) is None
    assert stored(repository)["state"] == "UNKNOWN"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT failure_count FROM stage_job")).scalar_one()
            == 0
        )


def test_same_attempt_cannot_send_twice(repository: Repository) -> None:
    _queue, _lease, submission = leased(repository)
    submission.before_send(request())
    with pytest.raises(ValueError, match=BLOCKER):
        submission.before_send(request())


def test_stale_worker_cannot_create_dispatch(repository: Repository) -> None:
    _queue, _lease, submission = leased(repository)
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        replace(submission, worker_id="stale").before_send(request())
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_compute_submission")
            ).scalar_one()
            == 0
        )


def test_pre_http_identity_failure_is_recorded_as_not_sent(
    repository: Repository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue, lease, submission = leased(repository)
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:1")
    client = ProviderClient(RELEASE)
    client.submission = submission
    transport = Mock(side_effect=ProviderFailure("ASC_COMPUTE_PEER_IDENTITY_REJECTED"))
    monkeypatch.setattr(client, "_request", transport)
    with pytest.raises(ProviderFailure, match="PEER_IDENTITY_REJECTED"):
        client.infer("one:attempt-1", {})
    assert stored(repository)["state"] == "NOT_SENT"
    queue.fail(lease, "ASC_COMPUTE_PEER_IDENTITY_REJECTED")
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_job SET available_at=now()"))
    retried = Queue(repository.engine).claim("new-worker", RELEASE)
    assert retried is not None and retried.attempt == lease.attempt + 1


def test_result_and_journal_completion_roll_back_together(
    repository: Repository,
) -> None:
    queue, lease, submission = leased(repository)
    submission.before_send(request())
    submission.received({"output": {"outcome": "REJECT"}})
    with pytest.raises(ValueError):
        queue.complete(lease, "REJECT", {}, ("synthetic-test-topic", b"invalid-json"))
    assert stored(repository)["state"] == "RECEIVED"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT state FROM stage_job")).scalar_one()
            == "RUNNING"
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_assessment")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(text("SELECT count(*) FROM stage_outbox")).scalar_one()
            == 0
        )
    assert queue.complete(lease, "REJECT", {}, None)
    assert stored(repository)["state"] == "COMPLETED"


def test_no_result_can_complete_a_dispatched_request_without_a_reply(
    repository: Repository,
) -> None:
    queue, lease, submission = leased(repository)
    submission.before_send(request())
    with pytest.raises(ValueError, match=BLOCKER):
        queue.complete(lease, "REJECT", {}, None)
    assert stored(repository)["state"] == "SENDING"


def test_database_refuses_rewriting_dispatched_request_bytes(
    repository: Repository,
) -> None:
    _queue, _lease, submission = leased(repository)
    submission.before_send(request())
    with (
        pytest.raises(Exception, match="COMPUTE_SUBMISSION_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(
            text("UPDATE stage_compute_submission SET request_body='corrupted'::bytea")
        )
    assert bytes(stored(repository)["request_body"]) == request()


def test_domain_review_cannot_clear_an_unknown_dispatch(repository: Repository) -> None:
    queue, lease, submission = leased(repository)
    submission.before_send(request())
    queue.fail(lease, "ASC_COMPUTE_UNREACHABLE")
    with pytest.raises(ReviewConflict, match=BLOCKER):
        OperatorReview(repository.engine).decide(
            lease.job_id,
            action="REJECT",
            reason="TECHNICAL",
            comment="",
            expected_attempt=lease.attempt,
            actor="synthetic-test-operator",
            idempotency_key="not-a-compute-reconciliation",
        )
    assert stored(repository)["state"] == "UNKNOWN"


@pytest.mark.parametrize(
    "action",
    [
        "DELETE FROM stage_compute_submission",
        "UPDATE stage_compute_submission SET release_digest='sha256:'||repeat('b',64)",
    ],
)
def test_submission_history_is_immutable(repository: Repository, action: str) -> None:
    _queue, _lease, submission = leased(repository)
    submission.before_send(request())
    with (
        pytest.raises(Exception, match="COMPUTE_SUBMISSION_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text(action))
    assert stored(repository)["state"] == "SENDING"
