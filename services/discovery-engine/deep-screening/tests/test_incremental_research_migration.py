"""Schema14 adds research state without rewriting existing work or history."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from conftest import owned_repository
from sqlalchemy import text
from test_user_policy_binding_migration import rows, upgrade
from test_user_policy_binding_postgresql import bound_step, claim, policy, user_target

from deep_screening import compute_journal
from deep_screening.contracts import digest, encode
from deep_screening.storage import Repository


@pytest.fixture
def schema13_repository() -> Iterator[Repository]:
    yield from owned_repository("20261126_0013")


def test_schema14_preserves_all_existing_rows_unknown_and_actual_hold(
    schema13_repository: Repository,
) -> None:
    repository = schema13_repository
    target, policy_ref = user_target(repository), policy(repository)
    request, _ = bound_step(repository, target, policy_ref)
    lease = claim(repository, target, request)
    release = digest(b"historical release")
    journal = compute_journal.Submission(
        repository.engine, lease.job_id, lease.attempt, lease.worker_id, release
    )
    journal.before_send(
        encode(
            {
                "schema_version": 1,
                "owner": "deep-screening",
                "task": "SENSOR_SURFACE",
                "release_digest": release,
                "request_id": "historical-unknown",
                "input": {},
            }
        )
    )
    repository.fail(lease, "DSS_MODEL_UNREACHABLE")
    before = rows(repository)
    upgrade(repository, "20261126_0014")
    repository.verify_schema()
    assert rows(repository, tuple(before)) == before
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT state,attempt FROM deep_compute_submission")
            ).one()
        ) == ("UNKNOWN", 1)
        assert (
            connection.execute(
                text("SELECT state FROM deep_publication_review")
            ).scalar_one()
            == "AWAITING_RESULT"
        )
        for table in (
            "deep_research_session",
            "deep_research_resource",
            "deep_research_batch",
        ):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 0
            )
    assert repository.desired_state("worker") == ("PAUSED", 0)


def test_schema14_refuses_foreign_owner_before_creating_tables(
    schema13_repository: Repository,
) -> None:
    repository = schema13_repository
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE deep_identity SET owner='foreign-owner'"))
    with pytest.raises(RuntimeError, match="REFUSING_FOREIGN_DATABASE"):
        upgrade(repository, "20261126_0014")
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "20261126_0013"
        )
        assert (
            connection.execute(
                text("SELECT to_regclass('deep_research_session')")
            ).scalar_one()
            is None
        )


def test_schema14_cannot_drop_research_history(repository: Repository) -> None:
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    with (
        pytest.raises(RuntimeError, match="must be retained"),
        repository.engine.begin() as connection,
    ):
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.downgrade(config, "20261126_0013")
    repository.verify_schema()
