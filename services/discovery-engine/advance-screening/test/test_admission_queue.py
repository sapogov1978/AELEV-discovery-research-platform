"""Real PostgreSQL proves unadmitted work keeps its queue position and attempts."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest
from runtime_fixtures import command, context
from sqlalchemy import text
from test_compute_provider import release, status

from advance_screening.compute_provider import ProviderClient
from advance_screening.events import COMMAND_TOPIC, digest
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.worker import Worker


def test_policy_scope_filters_before_lease_without_counting_failure(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    material = context()
    queue.accept(COMMAND_TOPIC, "", command("scoped-job", material))
    assert queue.claim("worker", policy_refs=()) is None
    assert queue.claim("worker", policy_refs=(digest(b"another-policy"),)) is None
    with repository.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT state,attempt,failure_count FROM stage_job "
                "WHERE job_id='scoped-job'"
            )
        ).one()
        assert tuple(row) == ("PENDING", 0, 0)
    lease = queue.claim("worker", policy_refs=(material["policy_ref"],))
    assert lease is not None and lease.job_id == "scoped-job"


def test_ready_provider_self_admission_cannot_lease_even_with_running_control(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = release("QUALITY_ADMITTED")
    path = tmp_path / "provider-release.json"
    path.write_bytes(raw)
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    monkeypatch.delenv("AELEV_ASC_COMPUTE_ADMISSION_FILE", raising=False)
    monkeypatch.setattr(
        ProviderClient, "_request", Mock(return_value=status(digest(raw)))
    )
    Queue(repository.engine).accept(COMMAND_TOPIC, "", command("held-job", context()))
    control = repository.processes.overview()["processes"]
    revision = next(row["revision"] for row in control if row["role"] == "worker")  # type: ignore[union-attr]
    repository.processes.command(
        "worker",
        action="RESUME",
        actor_id="synthetic-test-operator",
        idempotency_key="isolated-test-resume",
        expected_revision=revision,
        rationale="Disposable PostgreSQL admission regression",
    )
    worker = Worker(repository, path, digest(raw))
    assert not worker.once()
    assert worker.blocker == "ASC_COMPUTE_ADMISSION_MISSING"
    with repository.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT state,attempt,failure_count FROM stage_job "
                "WHERE job_id='held-job'"
            )
        ).one()
        assert tuple(row) == ("PENDING", 0, 0)
    assert repository.processing()["processing_requested"] is True
    assert repository.processing()["processing_enabled"] is False


def test_unvalidated_backlog_does_not_hide_later_admitted_policy(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    for index in range(101):
        queue.accept(COMMAND_TOPIC, "", command(f"waiting-{index}", context()))
    admitted = context()
    admitted["policy_ref"] = digest(b"admitted-policy")
    queue.accept(COMMAND_TOPIC, "", command("admitted-job", admitted))
    lease = queue.claim("worker", policy_refs=(admitted["policy_ref"],))
    assert lease is not None and lease.job_id == "admitted-job"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM stage_job WHERE job_id LIKE 'waiting-%' "
                    "AND state='PENDING' AND attempt=0 AND failure_count=0"
                )
            ).scalar_one()
            == 101
        )
