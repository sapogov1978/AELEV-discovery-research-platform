"""Real owner SQL checkpoints; synthetic source bytes and compute responses only."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from semantic_fixtures import accepted_event, model_output, publication
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_scope_state_postgresql import (
    _admission,  # pyright: ignore[reportPrivateUsage]
    _revoke,  # pyright: ignore[reportPrivateUsage]
)
from test_user_policy_binding_postgresql import bound_step, claim, policy, user_target

from deep_screening.compute_journal import Submission
from deep_screening.contracts import (
    SEMANTIC_PROFILE,
    digest,
    encode,
    validate_model_output,
)
from deep_screening.policy_projection import PolicyProjection
from deep_screening.research import INSTRUCTION_DIGEST, Document, ResearchResult
from deep_screening.research_batches import FrontierItem, ResearchCursor, SourceIdentity
from deep_screening.research_state import ResearchSession, ResearchState
from deep_screening.storage import Lease, Repository

RELEASE = digest(b"synthetic incremental release")
IMAGE = digest(b"synthetic incremental image")


def opened(repository: Repository) -> tuple[ResearchState, Lease, ResearchSession]:
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    state = ResearchState(repository.engine)
    context: dict[str, object] = {
        "subject_snapshot": PolicyProjection(repository.engine).resolve(policy_ref),
        "quality_feedback": None,
        "operator_selection": None,
        "semantic_profile": SEMANTIC_PROFILE,
        "instruction_digest": INSTRUCTION_DIGEST,
        "release_digest": RELEASE,
        "provider_image_digest": IMAGE,
    }
    session = state.open(lease, context, ResearchCursor.initial(lease.target_url))
    return state, lease, session


def observation(url: str, body: bytes = b"Independent public observation") -> Document:
    return Document(
        url,
        200,
        digest(body),
        body.decode(),
        (),
        body=body,
        content_type="text/plain",
        headers={"content-type": "text/plain"},
    )


def prepared(
    state: ResearchState,
    lease: Lease,
    session: ResearchSession,
    *,
    terminal: bool = False,
    body: bytes = b"Independent public observation",
) -> tuple[ResearchCursor, dict[str, object], Document]:
    previous = session.cursor
    url = lease.target_url.rstrip("/") + f"/part-{previous.batch_ordinal}"
    document = replace(observation(url, body), depth=previous.batch_ordinal)
    cursor = replace(
        previous,
        frontier=() if terminal else (FrontierItem(url + "/next", 2),),
        seen_urls=tuple(
            dict.fromkeys(
                (*previous.seen_urls, url, *((url + "/next",) if not terminal else ()))
            )
        ),
        completed_urls=previous.completed_urls + (url,),
        batch_urls=(url,),
        source_identities=previous.source_identities
        + (SourceIdentity(url, document.content_digest, "text/plain", 200),),
        total_requests=previous.total_requests + 1,
        maximum_depth_reached=max(previous.maximum_depth_reached, document.depth),
    )
    document = state.record_resource(
        lease, "DOCUMENT", document, datetime.now(UTC).isoformat(), cursor
    )
    research = ResearchResult(
        (document,),
        len(cursor.seen_urls),
        False,
        observed_at=cursor.observed_at,
        subject_snapshot=cast(dict[str, object], session.context["subject_snapshot"]),
        semantic_profile=SEMANTIC_PROFILE,
        batch_ordinal=cursor.batch_ordinal,
        frontier_remaining=len(cursor.frontier),
        frontier_exhausted=not cursor.frontier,
        total_requests=cursor.total_requests,
    )
    task = research.model_input(lease.target_url)
    assert state.stage_batch(lease, cursor, task) == cursor.batch_ordinal
    return cursor, task, document


def received(
    repository: Repository,
    lease: Lease,
    task: dict[str, object],
    document: Document,
    decision: str = "REVIEW",
    *,
    receive: bool = True,
) -> tuple[dict[str, object], dict[str, object]]:
    output: dict[str, object] = (
        model_output(document.model_value())
        if decision == "SUITABLE"
        else {"decision": decision, "candidates": [], "unknown_scope": "Unproved scope"}
    )
    envelope = {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "request_id": f"synthetic:{lease.job_id}:{lease.attempt}",
        "release_digest": RELEASE,
        "input": task,
    }
    response: dict[str, object] = {
        key: value for key, value in envelope.items() if key != "input"
    }
    response["output"] = output
    journal = Submission(
        repository.engine, lease.job_id, lease.attempt, lease.worker_id, RELEASE
    )
    journal.before_send(encode(envelope))
    if receive:
        journal.received(response)
    validated = validate_model_output(
        output, site_url=lease.target_url, semantic_profile=SEMANTIC_PROFILE
    )
    return response, validated


def checkpoint(
    state: ResearchState,
    lease: Lease,
    cursor: ResearchCursor,
    task: dict[str, object],
    response: dict[str, object],
    result: dict[str, object],
) -> Lease:
    return state.checkpoint_nonfinal(
        lease,
        batch_ordinal=cursor.batch_ordinal,
        task_input=task,
        response=response,
        result=result,
    )


def rows(repository: Repository, table: str) -> list[str]:
    with repository.engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    f'SELECT to_jsonb(t)::text FROM "{table}" t '
                    "ORDER BY to_jsonb(t)::text"
                )
            ).scalars()
        )


def test_review_checkpoint_then_qualified_completion_keeps_one_held_packet(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    cursor, task, document = prepared(state, lease, session)
    response, result = received(repository, lease, task, document)
    next_lease = checkpoint(state, lease, cursor, task, response, result)
    old_journal = rows(repository, "deep_compute_submission")
    assert next_lease.attempt == lease.attempt + 1
    session = state.open(
        next_lease, session.context, ResearchCursor.initial(lease.target_url)
    )
    assert session.cursor.batch_ordinal == 2
    cursor, task, document = prepared(state, next_lease, session, terminal=True)
    response, result = received(repository, next_lease, task, document, "SUITABLE")
    repository.complete(
        next_lease,
        result,
        coverage={"unknown_scope": result["unknown_scope"]},
        model_release_digest=RELEASE,
        instruction_digest=INSTRUCTION_DIGEST,
        execution_evidence={"task_input": task, "task_response": response},
        research_batch_ordinal=cursor.batch_ordinal,
    )
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT state,attempt,failure_count FROM deep_job")
            ).one()
        ) == ("COMPLETED", 2, 0)
        assert list(
            connection.execute(
                text("SELECT state FROM deep_compute_submission ORDER BY attempt")
            ).scalars()
        ) == ["COMPLETED", "COMPLETED"]
        assert list(
            connection.execute(
                text("SELECT state FROM deep_research_batch ORDER BY batch_ordinal")
            ).scalars()
        ) == ["APPLIED", "FINAL"]
        for table in ("deep_package", "deep_outbox", "deep_research_session"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 1
            )
        assert (
            connection.execute(
                text("SELECT state FROM deep_publication_review")
            ).scalar_one()
            == "PENDING"
        )
        assert (
            connection.execute(
                text("SELECT state FROM deep_research_session")
            ).scalar_one()
            == "COMPLETED"
        )
        old = connection.execute(
            text(
                "SELECT to_jsonb(t)::text FROM deep_compute_submission t "
                "WHERE attempt=1"
            )
        ).scalar_one()
        assert old_journal == [old]
    assert repository.next_outbox() is None


def test_checkpoint_lost_ack_is_idempotent_and_stale_lease_cannot_write(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    cursor, task, document = prepared(state, lease, session)
    response, result = received(repository, lease, task, document)
    current = checkpoint(state, lease, cursor, task, response, result)
    before = rows(repository, "deep_research_batch")
    assert checkpoint(state, lease, cursor, task, response, result) == current
    assert rows(repository, "deep_research_batch") == before
    assert not state.renew_lease(lease)
    assert state.renew_lease(current)
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        state.save_cursor(lease, cursor)
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        repository.complete(
            lease,
            result,
            coverage={},
            model_release_digest=RELEASE,
            instruction_digest=INSTRUCTION_DIGEST,
        )
    with pytest.raises(ValueError, match="CHECKPOINT_CONFLICT"):
        checkpoint(
            state,
            lease,
            cursor,
            {**task, "target_url": "https://other.test/"},
            response,
            result,
        )
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(text("SELECT attempt,failure_count FROM deep_job")).one()
        ) == (2, 0)


@pytest.mark.parametrize(
    "barrier", ["SENDING", "UNKNOWN", "wrong-response", "hold", "policy", "scope"]
)
def test_nonfinal_advance_fails_closed_without_required_evidence(
    repository: Repository, barrier: str
) -> None:
    state, lease, session = opened(repository)
    cursor, task, document = prepared(state, lease, session)
    response, result = received(
        repository, lease, task, document, receive=barrier != "SENDING"
    )
    if barrier in {"SENDING", "UNKNOWN"}:
        # Retained uncertain transport state is never a continuation checkpoint.
        with repository.engine.begin() as connection:
            if barrier == "UNKNOWN":
                connection.execute(
                    text("UPDATE deep_compute_submission SET state='UNKNOWN'")
                )
    elif barrier == "wrong-response":
        response = {**response, "request_id": "different-response"}
    elif barrier == "hold":
        with repository.engine.begin() as connection:
            connection.execute(text("DELETE FROM deep_publication_review"))
    elif barrier == "policy":
        with repository.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deep_policy_context_conflict("
                    "policy_ref,event_id,payload_digest) "
                    "VALUES(:policy,'new-conflict',:digest)"
                ),
                {
                    "policy": lease.effective_policy_ref,
                    "digest": digest(b"new conflict"),
                },
            )
    else:
        assert repository.ingest(_revoke(_admission(2, 0), 2))
    with pytest.raises(ValueError):
        checkpoint(state, lease, cursor, task, response, result)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 1
        )
        assert (
            connection.execute(
                text("SELECT state FROM deep_research_batch")
            ).scalar_one()
            == "PREPARED"
        )
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )


def test_resource_cache_survives_attempt_and_document_bytes_are_immutable(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    cursor, task, document = prepared(state, lease, session)
    response, result = received(repository, lease, task, document)
    current = checkpoint(state, lease, cursor, task, response, result)
    cached = state.load_resource(current, "DOCUMENT", document.url)
    assert cached is not None and cached.document == document
    session = state.open(
        current, session.context, ResearchCursor.initial(lease.target_url)
    )
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        state.record_resource(
            current,
            "DOCUMENT",
            observation(document.url, b"changed"),
            datetime.now(UTC).isoformat(),
            session.cursor,
        )
    assert len(rows(repository, "deep_document_snapshot")) == 1


@pytest.mark.parametrize(
    "initial_status,cache_control", [(503, ""), (200, "max-age=0"), (200, "no-cache")]
)
def test_robots_error_or_declared_expiry_can_refresh_without_losing_snapshot(
    repository: Repository, initial_status: int, cache_control: str
) -> None:
    state, lease, session = opened(repository)
    url = lease.site_url.rstrip("/") + "/robots.txt"
    old = replace(
        observation(url, b"old policy"),
        status=initial_status,
        headers={"content-type": "text/plain", "cache-control": cache_control},
    )
    state.record_resource(
        lease,
        "ROBOTS",
        old,
        (datetime.now(UTC) - timedelta(seconds=5)).isoformat(),
        session.cursor,
    )
    fresh = observation(url, b"User-agent: *\nAllow: /\n")
    stored = state.record_resource(
        lease, "ROBOTS", fresh, datetime.now(UTC).isoformat(), session.cursor
    )
    cached = state.load_resource(lease, "ROBOTS", url)
    assert cached is not None and cached.document == stored
    assert len(rows(repository, "deep_document_snapshot")) == 2


def test_saved_boundary_suspend_preserves_cursor_and_hold_for_same_step(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    cursor, _, _ = prepared(state, lease, session)
    state.suspend(lease, "DSS_RESEARCH_PAUSED")
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT state,failure_count,worker_id,lease_until FROM deep_job")
            ).one()
        ) == ("PENDING", 0, None, None)
        assert (
            connection.execute(text("SELECT state FROM deep_single_step")).scalar_one()
            == "RUNNING"
        )
        assert (
            connection.execute(
                text("SELECT state FROM deep_publication_review")
            ).scalar_one()
            == "AWAITING_RESULT"
        )
    request = lease.worker_id.removeprefix("single-step:")
    resumed = repository.claim(
        lease.worker_id,
        target_job_id=lease.job_id,
        step_id=request,
        require_subject=True,
    )
    assert resumed is not None and resumed.attempt == 2
    saved = state.open(
        resumed, session.context, ResearchCursor.initial(lease.target_url)
    )
    assert saved.cursor == cursor
    assert len(rows(repository, "deep_document_snapshot")) == 1


@pytest.mark.parametrize("last_decision", ["REVIEW", "UNSUITABLE"])
def test_exhausted_research_preserves_actual_model_outputs_as_owner_review(
    repository: Repository, last_decision: str
) -> None:
    state, lease, session = opened(repository)
    cursor, task, document = prepared(state, lease, session)
    response, result = received(repository, lease, task, document)
    current = checkpoint(state, lease, cursor, task, response, result)
    session = state.open(
        current, session.context, ResearchCursor.initial(lease.target_url)
    )
    cursor, task, document = prepared(state, current, session, terminal=True)
    response, result = received(repository, current, task, document, last_decision)
    state.finish_exhausted_review(
        current,
        batch_ordinal=2,
        task_input=task,
        response=response,
        result=result,
        coverage={"unknown_scope": "No qualified surface"},
    )
    with repository.engine.connect() as connection:
        job = connection.execute(
            text("SELECT state,decision,result,attempt,failure_count FROM deep_job")
        ).one()
        assert (job.state, job.decision, job.attempt, job.failure_count) == (
            "REVIEW",
            None,
            2,
            0,
        )
        assert job.result["research"]["source"] == "OWNER"
        assert job.result["enrichment"]["state"] == "REVIEW"
        assert "selection" not in job.result
        assert (
            connection.execute(
                text("SELECT state FROM deep_research_session")
            ).scalar_one()
            == "EXHAUSTED"
        )
        assert (
            connection.execute(
                text("SELECT state FROM deep_publication_review")
            ).scalar_one()
            == "NOT_REQUIRED"
        )
        for table in ("deep_package", "deep_outbox"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )
        outputs = list(
            connection.execute(
                text(
                    "SELECT response_body FROM deep_compute_submission ORDER BY attempt"
                )
            ).scalars()
        )
        assert len(outputs) == 2 and bytes(outputs[1]) == encode(response)


def test_empty_exhaustion_does_not_create_a_fake_dispatch(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    state.save_cursor(lease, replace(session.cursor, frontier=()))
    state.finish_exhausted_review(
        lease, coverage={"unknown_scope": "No usable public source"}
    )
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT state,decision,failure_count FROM deep_job")
            ).one()
        ) == ("REVIEW", None, 0)
        for table in ("deep_compute_submission", "deep_package", "deep_outbox"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )


def test_resume_reuses_frozen_observation_and_feedback_but_rejects_artifact_change(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    new_cursor = ResearchCursor.initial(lease.target_url)
    context = {**session.context, "quality_feedback": {"new": "not implicitly adopted"}}
    saved = state.open(lease, context, new_cursor)
    assert saved == session
    with pytest.raises(ValueError, match="CONTEXT_CONFLICT"):
        state.open(
            lease,
            {**context, "provider_image_digest": digest(b"different")},
            new_cursor,
        )


def test_authoritative_new_guidance_forks_session_and_preserves_history(
    repository: Repository,
) -> None:
    event = publication()
    policy_ref = event["data"]["policy_ref"]
    assert PolicyProjection(repository.engine).ingest(
        encode(event), topic="policy.published.v4"
    )
    assert repository.ingest(accepted_event(policy_ref))
    repository.command("worker", "RESUME", 0, "test", "Disposable guidance regression")
    lease = repository.claim("generation-worker", require_subject=True)
    assert lease is not None
    state = ResearchState(repository.engine)
    context: dict[str, object] = {
        "subject_snapshot": PolicyProjection(repository.engine).resolve(policy_ref),
        "quality_feedback": None,
        "operator_selection": None,
        "semantic_profile": SEMANTIC_PROFILE,
        "instruction_digest": INSTRUCTION_DIGEST,
        "release_digest": RELEASE,
        "provider_image_digest": IMAGE,
    }
    session = state.open(lease, context, ResearchCursor.initial(lease.target_url))
    _, _, document = prepared(state, lease, session, terminal=True)
    # An owner interruption leaves the current generation durably resumable.
    state.suspend(lease, "DSS_RESEARCH_PAUSED")
    with repository.engine.connect() as connection:
        revision = connection.execute(
            text("SELECT revision FROM deep_job")
        ).scalar_one()
        old_cursor = bytes(
            connection.execute(
                text("SELECT cursor_body FROM deep_research_session")
            ).scalar_one()
        )
    repository.operator_decide(
        lease.job_id,
        {
            "action": "SUITABLE",
            "reason": "Authoritative new selection",
            "locations": [],
            "unknown_scope": "Research must substantiate the selected domain",
        },
        expected_revision=revision,
        actor_id="test",
        idempotency_key="new-selection-1",
    )
    selected = repository.claim("new-guidance-worker", require_subject=True)
    assert selected is not None and selected.selection_source == "OPERATOR"
    assert selected.selection_id is not None and selected.operator_guidance is not None
    operator = {"decision_id": selected.selection_id, **selected.operator_guidance}
    new_context = {**context, "operator_selection": operator}
    fresh = state.open(selected, new_context, ResearchCursor.initial(lease.target_url))
    assert fresh.cursor.batch_ordinal == 1 and not fresh.cursor.completed_urls
    assert state.load_resource(selected, "DOCUMENT", document.url) is None
    with repository.engine.connect() as connection:
        assert list(
            connection.execute(
                text("SELECT state FROM deep_research_session ORDER BY created_at")
            ).scalars()
        ) == ["SUPERSEDED", "ACTIVE"]
        assert (
            bytes(
                connection.execute(
                    text(
                        "SELECT cursor_body FROM deep_research_session "
                        "WHERE state='SUPERSEDED'"
                    )
                ).scalar_one()
            )
            == old_cursor
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_document_snapshot")
            ).scalar_one()
            == 1
        )
    state.save_cursor(selected, replace(fresh.cursor, frontier=()))
    state.finish_exhausted_review(selected, coverage={"unknown_scope": "No evidence"})
    with repository.engine.connect() as connection:
        job = connection.execute(
            text("SELECT state,decision,result,failure_count FROM deep_job")
        ).one()
        assert (job.state, job.decision, job.failure_count) == ("REVIEW", "SUITABLE", 0)
        assert job.result["selection"]["source"] == "OPERATOR"
        assert job.result["selection"]["decision_id"] == selected.selection_id
        assert job.result["enrichment"]["source"] == "OWNER"
        assert (
            connection.execute(text("SELECT count(*) FROM deep_outbox")).scalar_one()
            == 0
        )


def test_multiple_batches_have_no_whole_site_page_depth_or_megabyte_cap(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    raw = b"Public observation. " * 7000
    for ordinal in range(1, 11):
        cursor, task, document = prepared(
            state, lease, session, terminal=ordinal == 10, body=raw
        )
        response, result = received(repository, lease, task, document)
        assert len(encode(task)) < 1048576
        if ordinal < 10:
            lease = checkpoint(state, lease, cursor, task, response, result)
            session = state.open(
                lease, session.context, ResearchCursor.initial(lease.target_url)
            )
        else:
            state.finish_exhausted_review(
                lease,
                batch_ordinal=ordinal,
                task_input=task,
                response=response,
                result=result,
                coverage={"unknown_scope": "No qualified surface"},
            )
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text(
                    "SELECT count(*),sum(octet_length(body)),"
                    "max((projection->>'depth')::int) FROM deep_document_snapshot "
                    "WHERE kind='DOCUMENT'"
                )
            ).one()
        ) == (10, len(raw) * 10, 10)
        assert len(raw) * 10 > 1048576
        assert tuple(
            connection.execute(text("SELECT attempt,failure_count FROM deep_job")).one()
        ) == (10, 0)
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM deep_research_batch "
                    "WHERE state IN ('APPLIED','FINAL')"
                )
            ).scalar_one()
            == 10
        )


def test_heartbeat_lock_wait_is_bounded_and_next_renewal_recovers(
    repository: Repository,
) -> None:
    state, lease, _ = opened(repository)
    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        repository.engine.begin() as connection,
    ):
        connection.execute(text("SELECT job_id FROM deep_job FOR UPDATE"))
        renewing = pool.submit(state.renew_lease, lease)
        with pytest.raises(DBAPIError, match="statement timeout"):
            renewing.result(timeout=10)
    assert state.renew_lease(lease)


def test_saved_omission_history_and_batch_offset_cannot_be_rewritten(
    repository: Repository,
) -> None:
    state, lease, session = opened(repository)
    saved = replace(
        session.cursor,
        omissions=({"url": lease.target_url, "reason": "SOURCE_TRUNCATED"},),
    )
    state.save_cursor(lease, saved)
    before = rows(repository, "deep_research_session")
    for forged in (
        replace(saved, omissions=()),
        replace(saved, omissions=({"url": lease.target_url, "reason": "OTHER"},)),
        replace(saved, batch_start_omissions=1),
    ):
        with pytest.raises(ValueError, match="CURSOR_CONFLICT"):
            state.save_cursor(lease, forged)
        assert rows(repository, "deep_research_session") == before
