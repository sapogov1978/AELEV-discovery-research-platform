"""Real owner transactions: explicit authority, stale views and concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any, cast

import pytest
from sqlalchemy import text
from test_compute_journal import leased, request, stored

from deep_screening.compute_journal import Submission
from deep_screening.compute_reconciliation import Reconciliation, ReconciliationConflict
from deep_screening.storage import Lease, Repository


def held(
    repository: Repository,
) -> tuple[Repository, Lease, Submission, Reconciliation, dict[str, Any]]:
    lease, submission = leased(repository)
    queue = repository
    submission.before_send(request())
    queue.fail(lease, "DSS_MODEL_UNREACHABLE")
    service = Reconciliation(repository.engine)
    detail = service.details(lease.job_id, str(stored(repository)["submission_id"]))
    return queue, lease, submission, service, detail


def command(detail: dict[str, Any], action: str = "RETRY") -> dict[str, Any]:
    return {
        "action": action,
        "expected_job_version": detail["job_version"],
        "expected_submission_version": detail["version"],
        "rationale": "Reviewed the uncertain synthetic dispatch",
    }


def controls(repository: Repository) -> list[str]:
    with repository.engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT to_jsonb(p)::text FROM deep_process_control p ORDER BY role"
                )
            ).scalars()
        )


def apply(
    service: Reconciliation, detail: dict[str, Any], action: str = "RETRY"
) -> dict[str, Any]:
    return service.command(
        detail["job_id"],
        detail["submission_id"],
        command(detail, action),
        actor="authenticated-operator",
        command_id=detail["command_ids"][action],
    )


def test_retry_is_audited_and_preserves_control_and_prior_request(
    repository: Repository,
) -> None:
    queue, lease, _submission, service, detail = held(repository)
    before = controls(repository)
    assert detail["request_body"] == request().decode()
    assert detail["request_format"] == "EXACT_UTF8_BYTES"
    assert detail["response_format"] == "CANONICAL_JSON"
    response = apply(service, detail)
    assert response["actor"] == "authenticated-operator"
    assert (
        response["job_state"] == "RETRY"
        and response["submission_state"] == "RECONCILED"
    )
    assert controls(repository) == before
    assert bytes(cast(bytes, stored(repository)["request_body"])) == request()
    refreshed = service.details(lease.job_id, detail["submission_id"])
    assert refreshed["resolution"]["actor"] == "authenticated-operator"
    assert refreshed["resolution"]["rationale"] == command(detail)["rationale"]
    retried = queue.claim("explicitly-authorized-next-attempt")
    assert retried is not None and retried.attempt == lease.attempt + 1


def test_abandon_is_technical_and_does_not_publish_a_verdict(
    repository: Repository,
) -> None:
    queue, _lease, _submission, service, detail = held(repository)
    before = controls(repository)
    response = apply(service, detail, "ABANDON")
    assert response["job_state"] == "FAILED"
    assert queue.claim("new-model") is None
    assert controls(repository) == before
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT decision FROM deep_job")).scalar_one()
            is None
        )
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )


def test_same_command_replays_the_original_receipt(repository: Repository) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    first = apply(service, detail)
    assert apply(service, detail) == first
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 1
        )


def test_key_reuse_with_different_intent_is_rejected(repository: Repository) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    apply(service, detail)
    with pytest.raises(ReconciliationConflict, match="IDEMPOTENCY_CONFLICT"):
        service.command(
            detail["job_id"],
            detail["submission_id"],
            {**command(detail), "rationale": "Different intent"},
            actor="authenticated-operator",
            command_id=detail["command_ids"]["RETRY"],
        )


def test_pending_queue_excludes_live_dispatch_without_changing_history(
    repository: Repository,
) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    service = Reconciliation(repository.engine)
    assert service.queue()["total"] == 0
    assert service.queue(state="ALL")["total"] == 1
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deep_job SET lease_until=clock_timestamp()-interval '1 second'"
            )
        )
    pending = service.queue()
    assert pending["total"] == 1 and pending["items"][0]["job_id"] == lease.job_id
    assert pending["items"][0]["can_reconcile"] is True
    assert stored(repository)["state"] == "SENDING"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT state FROM deep_job")).scalar_one()
            == "RUNNING"
        )


def test_live_worker_cannot_be_reconciled(repository: Repository) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    service = Reconciliation(repository.engine)
    detail = service.details(lease.job_id, str(stored(repository)["submission_id"]))
    assert not detail["can_reconcile"]
    with pytest.raises(ReconciliationConflict, match="IN_FLIGHT"):
        apply(service, detail)
    assert stored(repository)["state"] == "SENDING"


def test_late_response_invalidates_the_inspected_submission(
    repository: Repository,
) -> None:
    _queue, _lease, submission, service, detail = held(repository)
    submission.received({"output": {"outcome": "REVIEW"}})
    with pytest.raises(ReconciliationConflict, match="VIEW_CHANGED"):
        apply(service, detail)
    assert stored(repository)["state"] == "RECEIVED"


def test_changed_job_invalidates_the_command(repository: Repository) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE deep_job SET revision=revision+1"))
    with pytest.raises(ReconciliationConflict, match="VIEW_CHANGED"):
        apply(service, detail)
    assert stored(repository)["state"] == "UNKNOWN"


def test_competing_commands_commit_exactly_one_resolution(
    repository: Repository,
) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    results: list[dict[str, Any] | ReconciliationConflict] = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(apply, service, detail, action)
            for action in ["RETRY", "ABANDON"]
        ]
        for future in futures:
            try:
                results.append(future.result(timeout=10))
            except ReconciliationConflict as error:
                results.append(error)
    assert sum(isinstance(value, dict) for value in results) == 1
    assert sum(isinstance(value, ReconciliationConflict) for value in results) == 1
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 1
        )


def test_concurrent_duplicate_command_has_one_identical_receipt(
    repository: Repository,
) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = [executor.submit(apply, service, detail) for _ in range(2)]
        assert first.result(timeout=10) == second.result(timeout=10)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 1
        )


def test_audit_failure_rolls_back_release_and_job(repository: Repository) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    with repository.engine.begin() as connection:
        connection.execute(
            text("""CREATE FUNCTION injected_audit_failure() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'INJECTED_AUDIT_FAILURE'; END $$""")
        )
        connection.execute(
            text("""CREATE TRIGGER injected_audit_failure BEFORE INSERT
            ON deep_compute_reconciliation FOR EACH ROW
            EXECUTE FUNCTION injected_audit_failure()""")
        )
    with pytest.raises(Exception, match="INJECTED_AUDIT_FAILURE"):
        apply(service, detail)
    assert stored(repository)["state"] == "UNKNOWN"
    with repository.engine.begin() as connection:
        assert (
            connection.execute(text("SELECT state FROM deep_job")).scalar_one()
            == "REVIEW"
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 0
        )
        connection.execute(
            text("DROP TRIGGER injected_audit_failure ON deep_compute_reconciliation")
        )
    assert apply(service, detail)["job_state"] == "RETRY"


@pytest.mark.parametrize(
    "mutation",
    [
        "DELETE FROM deep_compute_reconciliation",
        "UPDATE deep_compute_reconciliation SET actor='rewritten'",
        "UPDATE deep_compute_submission SET submission_id=gen_random_uuid()",
    ],
)
def test_audit_and_submission_identity_are_immutable(
    repository: Repository, mutation: str
) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    apply(service, detail)
    with (
        pytest.raises(Exception, match="IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text(mutation))


@pytest.mark.parametrize(
    "change",
    [
        {"action": None},
        {"action": []},
        {"action": "RESUME"},
        {"rationale": " "},
        {"rationale": "x" * 1001},
        {"rationale": "x\x00y"},
        {"expected_job_version": "bad"},
        {"expected_submission_version": "bad"},
        {"actor": "injected"},
    ],
)
def test_invalid_command_cannot_release_the_hold(
    repository: Repository, change: dict[str, Any]
) -> None:
    _queue, _lease, _submission, service, detail = held(repository)
    with pytest.raises(ValueError, match="COMMAND_INVALID"):
        service.command(
            detail["job_id"],
            detail["submission_id"],
            {**command(detail), **change},
            actor="authenticated-operator",
            command_id=detail["command_ids"]["RETRY"],
        )
    assert stored(repository)["state"] == "UNKNOWN"


def test_new_operator_guidance_preserves_monotonic_dispatch_attempt(
    repository: Repository,
) -> None:
    lease, submission = leased(repository)
    submission.before_send(request())
    submission.received({"output": {"decision": "REVIEW"}})
    repository.complete(
        lease,
        {"decision": "REVIEW", "candidates": [], "unknown_scope": "Unproved"},
        coverage={},
        model_release_digest=submission.release_digest,
        instruction_digest="sha256:" + "a" * 64,
    )
    with repository.engine.connect() as connection:
        revision = connection.execute(
            text("SELECT revision FROM deep_job")
        ).scalar_one()
    repository.operator_decide(
        lease.job_id,
        {
            "action": "SUITABLE",
            "reason": "New owner guidance",
            "locations": [],
            "unknown_scope": "Model must verify this new instruction",
        },
        expected_revision=revision,
        actor_id="authenticated-operator",
        idempotency_key="new-guidance",
    )
    second = repository.claim("worker-for-new-guidance")
    assert second is not None and second.attempt == lease.attempt + 1
    next_submission = Submission(
        repository.engine,
        second.job_id,
        second.attempt,
        second.worker_id,
        submission.release_digest,
    )
    next_submission.before_send(request())
    with repository.engine.connect() as connection:
        assert connection.execute(
            text("SELECT attempt,state FROM deep_compute_submission ORDER BY attempt")
        ).all() == [(1, "COMPLETED"), (2, "SENDING")]


def test_technical_failure_budget_is_separate_from_dispatch_sequence(
    repository: Repository,
) -> None:
    first, _submission = leased(repository)
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE deep_job SET attempt=11"))
    lease = replace(first, attempt=11)
    for failure in range(3):
        repository.fail(lease, "DSS_RESEARCH_TEMPORARY_FAILURE")
        with repository.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT failure_count FROM deep_job")
                ).scalar_one()
                == failure + 1
            )
        claimed = repository.claim("retry-worker")
        if failure < 2:
            assert claimed is not None and claimed.attempt == lease.attempt + 1
            lease = claimed
        else:
            assert claimed is None
