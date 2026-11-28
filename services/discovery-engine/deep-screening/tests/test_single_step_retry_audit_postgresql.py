"""Real owner RETRY closes only its audit; paid requests are never replayed."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from admission_fixtures import RELEASE, configure
from research_fixtures import ORIGIN, Source
from sqlalchemy import text
from test_user_single_step_postgresql import TARGET, admitted_user

from deep_screening.model_connector import ModelConnector
from deep_screening.single_step import paused_status, step
from deep_screening.storage import Repository

OUTSIDE = "https://outside.test/not-admitted"


def exercise_retry(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    emulate_legacy_audit: bool = False,
) -> tuple[
    tuple[Any, ...],
    dict[str, Any],
    Source,
    list[dict[str, Any]],
    dict[str, Any],
]:
    configure(tmp_path, monkeypatch)
    job_id, policy_ref = admitted_user(repository)
    responses: dict[str, tuple[int, dict[str, str], bytes]] = {}
    for index in range(17):
        url = TARGET if index == 0 else TARGET + f"part-{index}"
        responses[url] = (
            200,
            {"content-type": "text/html"},
            (
                f"<p>Independent public observation {index}</p>"
                f'<a href="part-{index + 1}">Next observed page</a>'
            ).encode(),
        )
    responses[TARGET + "part-17"] = (
        302,
        {"content-type": "text/html", "location": OUTSIDE},
        b"Redirect to an unadmitted target",
    )
    source = Source(responses)
    sent: list[dict[str, Any]] = []

    def provider(
        _connector: ModelConnector, path: str, body: bytes | None = None
    ) -> dict[str, object]:
        if path == "/v1/status":
            return {
                "schema_version": 1,
                "owner": "deep-screening",
                "task": "SENSOR_SURFACE",
                "release_digest": RELEASE,
                "state": "READY",
                "blocker": None,
                "capabilities": ["INFERENCE"],
                "observed_at": datetime.now(UTC).isoformat(),
            }
        assert path == "/v1/infer" and body is not None
        envelope = cast(dict[str, Any], json.loads(body))
        sent.append(envelope)
        return {
            **{key: value for key, value in envelope.items() if key != "input"},
            "output": {
                "decision": "REVIEW",
                "candidates": [],
                "unknown_scope": "Continue the actually observed frontier",
            },
        }

    monkeypatch.setattr(ModelConnector, "_request", provider)
    args = (
        repository,
        str(uuid4()),
        job_id,
        "synthetic operator",
        "Exercise actual post-checkpoint resource failure without replay",
        ModelConnector("https://provider.test", RELEASE, 2, 30),
        source,
    )
    kwargs: dict[str, Any] = {
        "review_before_publish": True,
        "user_target": True,
        "target_url": TARGET,
        "policy_ref": policy_ref,
    }
    if emulate_legacy_audit:
        with monkeypatch.context() as legacy:
            legacy.setattr(
                "deep_screening.single_step._active_research",
                MagicMock(return_value=True),
            )
            result = step(*args, **kwargs)
    else:
        result = step(*args, **kwargs)
    return args, kwargs, source, sent, cast(dict[str, Any], result)


def retained_owner_rows(repository: Repository) -> dict[str, list[str]]:
    """Only the single-step audit is allowed to change during legacy repair."""
    with repository.engine.connect() as connection:
        tables = list(
            connection.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname=current_schema() "
                    "AND tablename<>'deep_single_step' ORDER BY tablename"
                )
            ).scalars()
        )
        return {
            table: list(
                connection.execute(
                    text(
                        f'SELECT to_jsonb(t)::text FROM "{table}" t '
                        "ORDER BY to_jsonb(t)::text"
                    )
                ).scalars()
            )
            for table in tables
        }


def assert_native_retry(
    repository: Repository, source: Source, sent: list[dict[str, Any]]
) -> None:
    assert len(sent) == 2
    assert [len(envelope["input"]["documents"]) for envelope in sent] == [8, 8]
    assert source.calls[0][0] == ORIGIN + "robots.txt"
    assert len(source.calls) == 19
    assert len({url for url, _ in source.calls}) == 19
    assert OUTSIDE not in {url for url, _ in source.calls}
    with repository.engine.connect() as connection:
        job = connection.execute(
            text(
                "SELECT state,error_code,attempt,failure_count,worker_id,lease_until "
                "FROM deep_job"
            )
        ).one()
        assert tuple(job) == (
            "RETRY",
            "DSS_REDIRECT_OUTSIDE_TARGET",
            3,
            1,
            None,
            None,
        )
        assert (
            connection.execute(
                text("SELECT state FROM deep_research_session")
            ).scalar_one()
            == "ACTIVE"
        )
        journal = list(
            connection.execute(
                text(
                    "SELECT attempt,state,request_body FROM deep_compute_submission "
                    "ORDER BY attempt"
                )
            )
        )
        assert [(row.attempt, row.state) for row in journal] == [
            (1, "COMPLETED"),
            (2, "COMPLETED"),
        ]
        assert [json.loads(bytes(row.request_body)) for row in journal] == sent
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM deep_compute_submission "
                    "WHERE state IN ('SENDING','RECEIVED','UNKNOWN')"
                )
            ).scalar_one()
            == 0
        )
        for table in ("deep_package", "deep_outbox"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )


def assert_incomplete(result: dict[str, Any]) -> None:
    assert result["state"] == "INCOMPLETE"
    output = result["result"]
    assert output["research_in_progress"] is False
    assert output["processing_enabled"] is False
    assert output["genuine_positive_candidate"] is False
    assert output["genuine_user_positive_candidate"] is False
    assert output["user_confirmation_required"] is False
    assert output["job"]["state"] == "RETRY"
    assert output["job"]["error_code"] == "DSS_REDIRECT_OUTSIDE_TARGET"


def test_resource_failure_after_two_paid_batches_finishes_audit_without_replay(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, kwargs, source, sent, result = exercise_retry(
        repository, tmp_path, monkeypatch
    )
    assert_native_retry(repository, source, sent)
    assert_incomplete(result)
    assert paused_status(repository) == {
        "owner": "deep-screening",
        "desired_state": "PAUSED",
        "active_leases": 0,
        "active_steps": 0,
        "ready_for_bounded_processing": True,
    }
    with repository.engine.connect() as connection:
        audit = connection.execute(
            text("SELECT state,finished_at FROM deep_single_step")
        ).one()
        assert audit.state == "INCOMPLETE" and audit.finished_at is not None
    before = retained_owner_rows(repository)
    calls = list(source.calls)
    forbidden = MagicMock(
        side_effect=AssertionError("No replay of an incomplete command")
    )
    monkeypatch.setattr("deep_screening.single_step.run_once", forbidden)
    assert step(*args, **kwargs) == result
    forbidden.assert_not_called()
    assert source.calls == calls and len(sent) == 2
    assert retained_owner_rows(repository) == before


def test_same_uuid_repairs_legacy_running_retry_audit_without_touching_owner_work(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, kwargs, source, sent, legacy = exercise_retry(
        repository, tmp_path, monkeypatch, emulate_legacy_audit=True
    )
    assert_native_retry(repository, source, sent)
    assert legacy["state"] == "RUNNING"
    assert legacy["result"]["research_in_progress"] is True
    assert paused_status(repository)["active_steps"] == 1
    before = retained_owner_rows(repository)
    calls = list(source.calls)
    forbidden = MagicMock(
        side_effect=AssertionError("Legacy repair must not resume work")
    )
    monkeypatch.setattr("deep_screening.single_step.run_once", forbidden)
    forbidden_io = MagicMock(side_effect=AssertionError("Repair has no network phase"))
    monkeypatch.setattr(ModelConnector, "_request", forbidden_io)
    monkeypatch.setattr(source, "fetch", forbidden_io)
    repaired = cast(dict[str, Any], step(*args, **kwargs))
    assert_incomplete(repaired)
    assert repaired["result"]["audit_finalized_without_dispatch"] is True
    forbidden.assert_not_called()
    forbidden_io.assert_not_called()
    assert retained_owner_rows(repository) == before
    assert source.calls == calls and len(sent) == 2
    assert paused_status(repository)["active_steps"] == 0
    with repository.engine.connect() as connection:
        audit = connection.execute(
            text("SELECT state,finished_at FROM deep_single_step")
        ).one()
        assert audit.state == "INCOMPLETE" and audit.finished_at is not None
    assert step(*args, **kwargs) == repaired
    forbidden.assert_not_called()
    forbidden_io.assert_not_called()


def test_legacy_audit_cannot_close_while_general_worker_is_enabled(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, kwargs, source, sent, legacy = exercise_retry(
        repository, tmp_path, monkeypatch, emulate_legacy_audit=True
    )
    assert_native_retry(repository, source, sent)
    assert legacy["state"] == "RUNNING"
    # A disposable SQL fixture, never an instruction to resume a live worker.
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deep_process_control SET desired_state='RUNNING',"
                "revision=revision+1 WHERE role='worker'"
            )
        )
    before = retained_owner_rows(repository)
    with repository.engine.connect() as connection:
        audit_before = connection.execute(
            text("SELECT to_jsonb(s)::text FROM deep_single_step s")
        ).scalar_one()
    forbidden = MagicMock(side_effect=AssertionError("Enabled worker forbids repair"))
    monkeypatch.setattr("deep_screening.single_step.run_once", forbidden)
    monkeypatch.setattr(ModelConnector, "_request", forbidden)
    monkeypatch.setattr(source, "fetch", forbidden)
    try:
        value = step(*args, **kwargs)
    except ValueError as error:
        assert str(error) == "DSS_SINGLE_STEP_REQUIRES_DRAINED_PAUSE"
    else:
        assert value["state"] == "RUNNING"
    forbidden.assert_not_called()
    assert retained_owner_rows(repository) == before
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT to_jsonb(s)::text FROM deep_single_step s")
            ).scalar_one()
            == audit_before
        )
