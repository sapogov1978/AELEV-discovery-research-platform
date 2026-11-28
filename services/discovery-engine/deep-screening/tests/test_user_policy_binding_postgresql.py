"""Real owner transactions for explicit USER context; no web or model calls."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest
from semantic_fixtures import model_output, publication
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from test_scope_state_postgresql import _admission, _mode, _revoke

from deep_screening import compute_journal
from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import PolicyContextError, PolicyProjection
from deep_screening.publication_review import register as register_review
from deep_screening.storage import Lease, Repository
from deep_screening.user_policy_binding import (
    bind_user_target,
    read_user_policy_binding,
)

ACTOR = "disposable-owner-test"
RATIONALE = "Exact bounded USER context regression"


def user_target(repository: Repository, major: int = 2) -> dict[str, str]:
    """Apply real Scope contracts instead of activating a job through SQL."""
    admission = _admission(major, 0)
    assert repository.ingest(_mode(major, "USER_LIST", 2, 1))
    assert repository.ingest(admission)
    with repository.engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT j.job_id,a.acceptance_id,a.target_id,a.target_url,"
                    "a.policy_ref source_scope_ref FROM deep_job j "
                    "JOIN deep_acceptance a USING(acceptance_id)"
                )
            )
            .mappings()
            .one()
        )
    return {key: cast(str, value) for key, value in row.items()}


def policy(repository: Repository, *, alternate: bool = False) -> str:
    event = publication()
    if alternate:
        event["id"] = "another-publication-event"
        event["data"]["publication_id"] = "published-2"
        event["data"]["title"] = "Another public observation policy"
        definition = {
            key: event["data"][key]
            for key in (
                "title",
                "description",
                "source_language",
                "positive_terms",
                "negative_terms",
                "target_actions",
            )
        }
        event["data"]["policy_ref"] = digest(encode(definition))
        event["subject"] = "policy/" + event["data"]["policy_ref"]
    assert PolicyProjection(repository.engine).ingest(
        encode(event), topic="policy.published.v4"
    )
    return cast(str, event["data"]["policy_ref"])


def audit_step(
    connection: Connection,
    target: dict[str, str],
    policy_ref: str,
    *,
    request_id: str | None = None,
    include_user: bool = True,
    include_hold: bool = True,
) -> str:
    request = request_id or str(uuid4())
    value: dict[str, object] = {
        "job_id": target["job_id"],
        "actor": ACTOR,
        "rationale": RATIONALE,
    }
    if include_hold:
        value["review_before_publish"] = True
    if include_user:
        value["user_target"] = {
            "target_url": target["target_url"],
            "policy_ref": policy_ref,
        }
    connection.execute(
        text(
            "INSERT INTO deep_single_step(request_id,job_id,actor,rationale,"
            "request_digest,state) VALUES(:id,:job,:actor,:rationale,:digest,'RUNNING')"
        ),
        {
            "id": request,
            "job": target["job_id"],
            "actor": ACTOR,
            "rationale": RATIONALE,
            "digest": digest(encode(value)),
        },
    )
    return request


def bind(
    connection: Connection, target: dict[str, str], policy_ref: str, request: str
) -> dict[str, object]:
    return bind_user_target(
        connection,
        job_id=target["job_id"],
        target_url=target["target_url"],
        policy_ref=policy_ref,
        request_id=request,
        actor=ACTOR,
        rationale=RATIONALE,
    )


def bound_step(
    repository: Repository, target: dict[str, str], policy_ref: str
) -> tuple[str, dict[str, object]]:
    with repository.engine.begin() as connection:
        request = audit_step(connection, target, policy_ref)
        result = bind(connection, target, policy_ref, request)
        register_review(connection, request, target["job_id"], ACTOR, RATIONALE)
    return request, result


def claim(repository: Repository, target: dict[str, str], request: str) -> Lease:
    lease = repository.claim(
        "single-step:" + request,
        target_job_id=target["job_id"],
        step_id=request,
        require_subject=True,
    )
    assert lease is not None
    return lease


@pytest.mark.parametrize("guard", ["missing-hold", "wrong-worker"])
def test_user_claim_requires_actual_hold_and_exact_worker(
    repository: Repository, guard: str
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    with repository.engine.begin() as connection:
        request = audit_step(connection, target, policy_ref)
        bind(connection, target, policy_ref, request)
        if guard != "missing-hold":
            register_review(connection, request, target["job_id"], ACTOR, RATIONALE)
    worker = "single-step:" + request if guard == "missing-hold" else "wrong-worker"
    assert (
        repository.claim(
            worker,
            target_job_id=target["job_id"],
            step_id=request,
            require_subject=True,
        )
        is None
    )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 0
        )
        for table in (
            "deep_compute_submission",
            "deep_document_snapshot",
            "deep_outbox",
        ):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )


def complete(
    repository: Repository, lease: Lease, *, decision: str = "SUITABLE"
) -> None:
    result = model_output(
        {"url": lease.target_url, "content_digest": digest(b"synthetic observation")}
    )
    result["decision"] = decision
    if decision != "SUITABLE":
        result["candidates"] = []
    with repository.engine.connect() as connection:
        snapshot = connection.execute(
            text("SELECT snapshot FROM deep_policy_context WHERE policy_ref=:policy"),
            {"policy": lease.effective_policy_ref},
        ).scalar_one()
    repository.complete(
        lease,
        result,
        coverage={},
        model_release_digest=digest(b"synthetic release"),
        instruction_digest=digest(b"synthetic instruction"),
        execution_evidence={"task_input": {"subject_snapshot": snapshot}},
    )


def assert_untouched(repository: Repository) -> None:
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_user_policy_binding")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_user_policy_step")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_single_step")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 0
        )
    assert repository.desired_state("worker") == ("PAUSED", 0)


@pytest.mark.parametrize("major", [1, 2], ids=["legacy-origin", "exact-target"])
def test_exact_user_step_has_pms_context_and_preserves_scope_identity(
    repository: Repository, major: int
) -> None:
    target = user_target(repository, major)
    policy_ref = policy(repository)
    request, binding = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    assert lease.policy_ref == target["source_scope_ref"] != policy_ref
    assert lease.effective_policy_ref == policy_ref
    assert lease.target_url == target["target_url"]
    assert lease.override_previous_stages and lease.selection_source == "MODEL"
    assert binding["publication_id"] == "published-1"
    complete(repository, lease)
    with repository.engine.connect() as connection:
        payload = connection.execute(
            text("SELECT payload FROM deep_package")
        ).scalar_one()
        data = json.loads(bytes(payload))["data"]
        assert data["scope_ref"] == target["source_scope_ref"]
        assert data["admission"]["source"] == "USER_RESEARCH_TARGET"
        assert data["admission"]["admission_id"] == target["acceptance_id"]
        assert read_user_policy_binding(connection, target["job_id"]) == binding
        review = connection.execute(
            text("SELECT state,event_id FROM deep_publication_review")
        ).one()
        assert tuple(review) == ("PENDING", json.loads(bytes(payload))["id"])
    admission = _admission(major, 0)
    assert repository.ingest(_revoke(admission, major))
    with repository.engine.connect() as connection:
        revocation = connection.execute(
            text("SELECT payload FROM deep_outbox WHERE topic LIKE '%revocation%'")
        ).scalar_one()
        assert (
            json.loads(bytes(revocation))["data"]["scope_ref"]
            == target["source_scope_ref"]
        )


@pytest.mark.parametrize("include_user,include_hold", [(False, True), (True, False)])
def test_untyped_or_unheld_audit_rolls_back_before_binding(
    repository: Repository, include_user: bool, include_hold: bool
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    with (
        pytest.raises(ValueError, match="USER_POLICY_STEP_NOT_AUTHORIZED"),
        repository.engine.begin() as connection,
    ):
        request = audit_step(
            connection,
            target,
            policy_ref,
            include_user=include_user,
            include_hold=include_hold,
        )
        bind(connection, target, policy_ref, request)
    assert_untouched(repository)


def test_missing_context_never_uses_an_available_neighbor(
    repository: Repository,
) -> None:
    target = user_target(repository)
    policy(repository)
    with (
        pytest.raises(PolicyContextError, match="MISSING_POLICY_CONTEXT"),
        repository.engine.begin() as connection,
    ):
        missing = digest(b"unpublished policy")
        request = audit_step(connection, target, missing)
        bind(connection, target, missing, request)
    assert_untouched(repository)


def test_exact_target_mismatch_cannot_widen_to_a_neighbor(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    wrong = {**target, "target_url": "https://scope-entry-0.test/research-neighbor/"}
    with (
        pytest.raises(ValueError, match="USER_TARGET_NOT_ELIGIBLE"),
        repository.engine.begin() as connection,
    ):
        request = audit_step(connection, wrong, policy_ref)
        bind(connection, wrong, policy_ref, request)
    assert_untouched(repository)


def test_new_request_after_retry_cannot_rebind_the_job(repository: Repository) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    first, original = bound_step(repository, target, policy_ref)
    other = policy(repository, alternate=True)
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_single_step SET state='INCOMPLETE' WHERE request_id=:id"),
            {"id": first},
        )
        connection.execute(text("UPDATE deep_job SET state='RETRY',attempt=1"))
    with (
        pytest.raises(ValueError, match="USER_POLICY_BINDING_CONFLICT"),
        repository.engine.begin() as connection,
    ):
        request = audit_step(connection, target, other)
        bind(connection, target, other, request)
    second, same = bound_step(repository, target, policy_ref)
    assert first != second and same == original
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 1
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_user_policy_step")
            ).scalar_one()
            == 2
        )


def test_job_binding_does_not_authorize_an_untyped_step_or_ordinary_v2_worker(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    first, _ = bound_step(repository, target, policy_ref)
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_single_step SET state='INCOMPLETE' WHERE request_id=:id"),
            {"id": first},
        )
        untyped = audit_step(connection, target, policy_ref, include_user=False)
    assert (
        repository.claim(
            "single-step:" + untyped,
            target_job_id=target["job_id"],
            step_id=untyped,
            require_subject=False,
        )
        is None
    )
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_single_step SET state='INCOMPLETE' WHERE request_id=:id"),
            {"id": untyped},
        )
    repository.command("worker", "RESUME", 0, ACTOR, RATIONALE)
    assert repository.claim("ordinary-v2", require_subject=True) is None
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 0
        )


def test_changed_audit_digest_cannot_reuse_the_user_authorization(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deep_single_step SET request_digest=:digest "
                "WHERE request_id=:id"
            ),
            {"id": request, "digest": digest(b"a different audit")},
        )
    assert (
        repository.claim(
            "single-step:" + request,
            target_job_id=target["job_id"],
            step_id=request,
            require_subject=True,
        )
        is None
    )


@pytest.mark.parametrize("table", ["deep_user_policy_binding", "deep_user_policy_step"])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
def test_binding_and_authorization_history_are_immutable(
    repository: Repository, table: str, operation: str
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    _, expected = bound_step(repository, target, policy_ref)
    statement = (
        f"UPDATE {table} SET binding_digest=binding_digest"
        if operation == "UPDATE"
        else f"DELETE FROM {table}"
    )
    with (
        pytest.raises(DBAPIError, match="USER_POLICY_BINDING_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text(statement))
    with repository.engine.connect() as connection:
        assert read_user_policy_binding(connection, target["job_id"]) == expected


def test_historical_context_survives_scope_deactivation_and_later_policy_conflict(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    request, expected = bound_step(repository, target, policy_ref)
    complete(repository, claim(repository, target, request), decision="UNSUITABLE")
    assert repository.ingest(_mode(2, "INTERNET", 3, 0))
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO deep_policy_context_conflict("
                "policy_ref,event_id,payload_digest) "
                "VALUES(:policy,'later-conflict',:digest)"
            ),
            {"policy": policy_ref, "digest": digest(b"conflicting publication")},
        )
        assert read_user_policy_binding(connection, target["job_id"]) == expected
        assert (
            connection.execute(text("SELECT active FROM deep_acceptance")).scalar_one()
            is False
        )


def test_scope_revocation_after_claim_prevents_completion(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    assert repository.ingest(_revoke(_admission(2, 0), 2))
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        complete(repository, lease)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM deep_package")).scalar_one()
            == 0
        )


def test_lost_actual_hold_after_claim_prevents_completion(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    with repository.engine.begin() as connection:
        connection.execute(
            text("DELETE FROM deep_publication_review WHERE step_request_id=:id"),
            {"id": request},
        )
    with pytest.raises(ValueError, match="USER_POLICY_STEP_NOT_AUTHORIZED"):
        complete(repository, lease)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT state FROM deep_job")).scalar_one()
            == "RUNNING"
        )
        for table in ("deep_package", "deep_outbox"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )


def test_completion_checks_the_effective_policy_and_cannot_use_a_forged_lease(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    other = policy(repository, alternate=True)
    with pytest.raises(ValueError, match="USER_POLICY_BINDING_CONFLICT"):
        complete(repository, replace(lease, effective_policy_ref=other))
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO deep_policy_context_conflict("
                "policy_ref,event_id,payload_digest) "
                "VALUES(:policy,'late-conflict',:digest)"
            ),
            {"policy": policy_ref, "digest": digest(b"late conflict")},
        )
    with pytest.raises(ValueError, match="POLICY_CONTEXT_CONFLICT"):
        complete(repository, lease)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )


def test_scope_row_lock_cannot_deadlock_binding_and_later_mode_blocks_claim(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)

    def timed_binding() -> tuple[str, dict[str, object]]:
        with repository.engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout='1s'"))
            request = audit_step(connection, target, policy_ref)
            result = bind(connection, target, policy_ref, request)
            register_review(connection, request, target["job_id"], ACTOR, RATIONALE)
            return request, result

    with repository.engine.begin() as scope_lock:
        scope_lock.execute(text("SELECT scope_id FROM deep_scope_state FOR UPDATE"))
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(timed_binding)
            request, _ = pending.result(timeout=5)
    assert repository.ingest(_mode(2, "INTERNET", 3, 0))
    assert (
        repository.claim(
            "single-step:" + request,
            target_job_id=target["job_id"],
            step_id=request,
            require_subject=True,
        )
        is None
    )


def test_unknown_dispatch_cannot_be_bypassed_by_a_new_user_binding(
    repository: Repository,
) -> None:
    target, policy_ref = user_target(repository), policy(repository)
    release = digest(b"synthetic release")
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deep_job SET state='RUNNING',attempt=1,"
                "worker_id='old-worker',lease_until=now()+interval '60 seconds'"
            )
        )
    submission = compute_journal.Submission(
        repository.engine, target["job_id"], 1, "old-worker", release
    )
    submission.before_send(
        encode(
            {
                "schema_version": 1,
                "owner": "deep-screening",
                "task": "SENSOR_SURFACE",
                "release_digest": release,
                "request_id": str(uuid4()),
            }
        )
    )
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
        )
    compute_journal.hold_expired(repository.engine)
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE deep_job SET state='RETRY'"))
    with (
        pytest.raises(ValueError, match="USER_TARGET_NOT_ELIGIBLE"),
        repository.engine.begin() as connection,
    ):
        request = audit_step(connection, target, policy_ref)
        bind(connection, target, policy_ref, request)
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT state,attempt,response_digest FROM deep_compute_submission")
        ).one()
        assert tuple(row) == ("UNKNOWN", 1, None)
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_user_policy_binding")
            ).scalar_one()
            == 0
        )
