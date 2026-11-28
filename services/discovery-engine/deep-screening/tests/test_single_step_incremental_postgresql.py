"""Resume only an unfinished audited research session, never a paid dispatch."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_user_single_step_postgresql import TARGET, admitted_user

from deep_screening import compute_journal
from deep_screening.contracts import SEMANTIC_PROFILE, digest
from deep_screening.model_connector import ModelConnector
from deep_screening.policy_projection import PolicyProjection
from deep_screening.research import INSTRUCTION_DIGEST, GatewayClient
from deep_screening.research_batches import ResearchCursor
from deep_screening.research_state import ResearchState
from deep_screening.single_step import step
from deep_screening.storage import Lease, Repository


@pytest.mark.parametrize("expired_crash", [False, True])
def test_same_user_command_resumes_cursor_and_preserves_one_binding_and_hold(
    repository: Repository, monkeypatch: pytest.MonkeyPatch, expired_crash: bool
) -> None:
    job_id, policy_ref = admitted_user(repository)
    request_id = str(uuid4())
    state = ResearchState(repository.engine)
    calls: list[Lease] = []
    observed_at: list[str] = []

    def research(
        owner: Repository, _connector: object, _gateway: object, worker: str, **kw: Any
    ) -> bool:
        lease = owner.claim(
            worker,
            target_job_id=kw["target_job_id"],
            step_id=kw["step_id"],
            require_subject=True,
        )
        assert lease is not None
        calls.append(lease)
        context: dict[str, object] = {
            "subject_snapshot": PolicyProjection(owner.engine).resolve(policy_ref),
            "quality_feedback": None,
            "operator_selection": None,
            "semantic_profile": SEMANTIC_PROFILE,
            "instruction_digest": INSTRUCTION_DIGEST,
            "release_digest": digest(b"fixture release"),
            "provider_image_digest": digest(b"fixture image"),
        }
        session = state.open(lease, context, ResearchCursor.initial(TARGET))
        observed_at.append(session.cursor.observed_at)
        if len(calls) == 1:
            if not expired_crash:
                state.suspend(lease, "DSS_RESEARCH_CONTROL_CHANGED")
            return True
        state.save_cursor(lease, replace(session.cursor, frontier=()))
        state.finish_exhausted_review(lease, coverage={"unknown_scope": "No source"})
        return True

    monkeypatch.setattr("deep_screening.single_step.run_once", research)
    args = (
        repository,
        request_id,
        job_id,
        "fixture operator",
        "One resumable USER command",
        cast(ModelConnector, MagicMock()),
        cast(GatewayClient, MagicMock()),
    )
    kwargs: dict[str, Any] = {
        "review_before_publish": True,
        "user_target": True,
        "target_url": TARGET,
        "policy_ref": policy_ref,
    }
    first = step(*args, **kwargs)
    assert first["state"] == "RUNNING"
    result = cast(dict[str, Any], first["result"])
    assert result["research_in_progress"]
    assert not result["genuine_user_positive_candidate"]
    hold_id = result["publication_review"]["review_id"]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT finished_at FROM deep_single_step")
            ).scalar_one()
            is None
        )
    if expired_crash:
        with pytest.raises(ValueError, match="REQUIRES_DRAINED_PAUSE"):
            step(*args, **kwargs)
        assert len(calls) == 1
        with repository.engine.begin() as connection:
            connection.execute(
                text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
            )
    resumed = step(*args, **kwargs)
    assert resumed["state"] == "INCOMPLETE"
    result = cast(dict[str, Any], resumed["result"])
    assert result["research_in_progress"] is False
    assert result["publication_review"]["review_id"] == hold_id
    assert result["publication_review"]["state"] == "NOT_REQUIRED"
    assert not result["genuine_user_positive_candidate"]
    assert len(calls) == 2 and calls[1].attempt == calls[0].attempt + 1
    assert observed_at[0] == observed_at[1]
    assert step(*args, **kwargs) == resumed
    assert len(calls) == 2
    with repository.engine.connect() as connection:
        for table in (
            "deep_single_step",
            "deep_user_policy_binding",
            "deep_user_policy_step",
            "deep_publication_review",
            "deep_research_session",
        ):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 1
            )
        assert (
            connection.execute(text("SELECT failure_count FROM deep_job")).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_submission")
            ).scalar_one()
            == 0
        )
    assert repository.desired_state("worker")[0] == "PAUSED"
    assert repository.next_outbox() is None


def test_unknown_dispatch_never_becomes_a_resumable_command(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep the actual request/response journal and UNKNOWN transition in SQL.
    from test_incremental_research_postgresql import opened, prepared, received

    state, lease, session = opened(repository)
    _, task, document = prepared(state, lease, session)
    received(repository, lease, task, document, receive=False)
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
        )
    compute_journal.hold_expired(repository.engine)
    with repository.engine.connect() as connection:
        request = (
            connection.execute(text("SELECT * FROM deep_single_step")).mappings().one()
        )
        binding = (
            connection.execute(text("SELECT * FROM deep_user_policy_binding"))
            .mappings()
            .one()
        )
        before = connection.execute(
            text("SELECT to_jsonb(s)::text FROM deep_compute_submission s")
        ).scalar_one()
    network = MagicMock(
        side_effect=AssertionError("Unknown dispatch cannot be replayed")
    )
    monkeypatch.setattr("deep_screening.single_step.run_once", network)
    # This fixture's audited digest is intentionally not a CLI request. A new
    # UUID is also forbidden while its existing RUNNING audit remains active.
    with pytest.raises(ValueError, match="REQUIRES_DRAINED_PAUSE"):
        step(
            repository,
            str(uuid4()),
            lease.job_id,
            request["actor"],
            request["rationale"],
            cast(ModelConnector, MagicMock()),
            cast(GatewayClient, MagicMock()),
            review_before_publish=True,
            user_target=True,
            target_url=lease.target_url,
            policy_ref=binding["policy_ref"],
        )
    network.assert_not_called()
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT to_jsonb(s)::text FROM deep_compute_submission s")
            ).scalar_one()
            == before
        )
