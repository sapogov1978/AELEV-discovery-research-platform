"""Upgrade the previous owner schema without changing queued work or controls."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from uuid import uuid4

import pytest
from runtime_fixtures import command as stage_command
from runtime_fixtures import context
from sqlalchemy import text
from test_compute_journal import leased, request

from advance_screening.events import COMMAND_TOPIC
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from alembic import command
from alembic.config import Config


def upgrade(repository: Repository, revision: str) -> None:
    with repository.engine.begin() as connection:
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.upgrade(config, revision)


@pytest.fixture
def previous_repository(repository: Repository) -> Generator[Repository]:
    schema = "asc_before_journal_" + uuid4().hex
    with repository.engine.begin() as connection:
        assert (
            connection.execute(text("SELECT current_database()")).scalar_one()
            == "test_ass"
        )
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = repository.engine.url.update_query_dict(
        {"options": "-csearch_path=" + schema}
    )
    previous = Repository(url.render_as_string(hide_password=False), mode="SERVICE")
    try:
        upgrade(previous, "20261019_0013")
        yield previous
    finally:
        previous.close()
        with repository.engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def retained(repository: Repository) -> dict[str, list[str]]:
    names = [
        "stage_job",
        "stage_inbox",
        "stage_assessment",
        "stage_outbox",
        "process_control",
        "stage_operator_decision",
        "stage_model_selection",
    ]
    with repository.engine.connect() as connection:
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


def test_migration_preserves_previous_queue_and_pause(
    previous_repository: Repository,
) -> None:
    Queue(previous_repository.engine).accept(
        COMMAND_TOPIC, "one", stage_command("one", context())
    )
    before = retained(previous_repository)
    assert before["stage_job"] and before["process_control"]
    upgrade(previous_repository, "head")
    previous_repository.verify_schema()
    assert retained(previous_repository) == before
    with previous_repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_compute_submission")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("received", [False, True])
def test_operator_migration_preserves_existing_dispatch_bytes(
    previous_repository: Repository, received: bool
) -> None:
    upgrade(previous_repository, "20261111_0014")
    _queue, _lease, submission = leased(previous_repository)
    submission.before_send(request())
    if received:
        submission.received({"output": {"outcome": "REVIEW"}})
    before = retained(previous_repository)
    with previous_repository.engine.connect() as connection:
        dispatch = connection.execute(
            text("SELECT to_jsonb(s)::text FROM stage_compute_submission s")
        ).scalar_one()
    upgrade(previous_repository, "head")
    previous_repository.verify_schema()
    assert retained(previous_repository) == before
    with previous_repository.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT (to_jsonb(s)-'submission_id')::text "
                    "FROM stage_compute_submission s"
                )
            ).scalar_one()
            == dispatch
        )
        assert connection.execute(
            text("SELECT submission_id IS NOT NULL FROM stage_compute_submission")
        ).scalar_one()
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_compute_reconciliation")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE stage_identity SET owner='foreign-owner'",
        "UPDATE stage_identity SET schema_version=10",
    ],
)
def test_migration_refuses_wrong_identity_before_ddl(
    previous_repository: Repository, mutation: str
) -> None:
    with previous_repository.engine.begin() as connection:
        connection.execute(text(mutation))
    with pytest.raises(RuntimeError, match="REFUSING_FOREIGN_STAGE_DATABASE"):
        upgrade(previous_repository, "head")
    with previous_repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT to_regclass('stage_compute_submission')")
            ).scalar_one()
            is None
        )
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "20261019_0013"
        )
