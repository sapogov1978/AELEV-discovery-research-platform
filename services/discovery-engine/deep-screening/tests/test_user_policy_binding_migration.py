"""Upgrade populated schema12 without changing prior work or history."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import owned_repository
from semantic_fixtures import accepted_event, publication
from sqlalchemy import text
from test_scope_state_postgresql import (
    _admission,  # pyright: ignore[reportPrivateUsage]
    _mode,  # pyright: ignore[reportPrivateUsage]
)

from alembic import command
from alembic.config import Config
from deep_screening import compute_journal
from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import PolicyProjection
from deep_screening.publication_review import register
from deep_screening.storage import Repository


@pytest.fixture
def prior_repository() -> Iterator[Repository]:
    yield from owned_repository("20261124_0012")


def rows(
    repository: Repository, tables: tuple[str, ...] | None = None
) -> dict[str, list[str]]:
    with repository.engine.connect() as connection:
        names = tables or tuple(
            connection.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname=current_schema() "
                    "AND tablename NOT IN ('deep_identity','alembic_version')"
                )
            ).scalars()
        )
        return {
            name: list(
                connection.execute(
                    text(
                        f'SELECT to_jsonb(t)::text FROM "{name}" t '
                        "ORDER BY to_jsonb(t)::text"
                    )
                ).scalars()
            )
            for name in names
        }


def upgrade(repository: Repository, revision: str) -> None:
    with repository.engine.begin() as connection:
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.upgrade(config, revision)


def test_current_schema_preserves_all_existing_rows_and_unknown_dispatch(
    prior_repository: Repository,
) -> None:
    repository = prior_repository
    publication_event = publication()
    assert PolicyProjection(repository.engine).ingest(
        encode(publication_event), topic="policy.published.v4"
    )
    # An inactive native target remains inactive; migration must not create its job.
    assert repository.ingest(_mode(2, "INTERNET", 2, 1))
    assert repository.ingest(_admission(2, 0))
    assert repository.ingest(accepted_event(publication_event["data"]["policy_ref"]))
    release = digest(b"historical isolated release")
    with repository.engine.begin() as connection:
        job = connection.execute(
            text(
                "UPDATE deep_job SET state='RUNNING',attempt=1,worker_id='old-worker',"
                "lease_until=now()+interval '60 seconds' RETURNING job_id"
            )
        ).scalar_one()
        request = str(uuid4())
        connection.execute(
            text(
                "INSERT INTO deep_single_step(request_id,job_id,actor,rationale,"
                "request_digest,state) VALUES(:id,:job,'test','Historical held step',"
                ":digest,'RUNNING')"
            ),
            {"id": request, "job": job, "digest": digest(b"historical audited step")},
        )
        register(connection, request, job, "test", "Historical held result")
    submission = compute_journal.Submission(
        repository.engine, job, 1, "old-worker", release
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
    before = rows(repository)
    with pytest.raises(RuntimeError, match="SCHEMA_NOT_READY"):
        repository.verify_schema()
    upgrade(repository, "head")
    repository.verify_schema()
    assert rows(repository, tuple(before)) == before
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT owner,schema_version FROM deep_identity")
            ).one()
        ) == ("deep-screening", 14)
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
        assert tuple(
            connection.execute(
                text(
                    "SELECT state,attempt,response_digest FROM deep_compute_submission"
                )
            ).one()
        ) == ("UNKNOWN", 1, None)
    assert repository.desired_state("worker") == ("PAUSED", 0)


def test_current_schema_refuses_history_destroying_downgrade(
    repository: Repository,
) -> None:
    with (
        pytest.raises(RuntimeError, match="Research checkpoints.*must be retained"),
        repository.engine.begin() as connection,
    ):
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.downgrade(config, "20261124_0012")
    repository.verify_schema()
