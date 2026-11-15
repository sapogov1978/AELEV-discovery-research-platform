"""Upgrade populated dispatch history without losing its canonical evidence."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import owned_repository
from sqlalchemy import text
from test_compute_journal import leased, request
from test_research_storage import retained_rows

from alembic import command
from alembic.config import Config
from deep_screening.storage import Repository


@pytest.fixture
def prior_journal_repository() -> Iterator[Repository]:
    yield from owned_repository("20261111_0008")


@pytest.mark.parametrize("received", [False, True])
def test_operator_migration_preserves_existing_dispatch_bytes(
    prior_journal_repository: Repository, received: bool
) -> None:
    repository = prior_journal_repository
    _lease, submission = leased(repository)
    submission.before_send(request())
    if received:
        submission.received({"output": {"decision": "REVIEW"}})
    before = retained_rows(repository)
    with repository.engine.connect() as connection:
        dispatch = connection.execute(
            text("SELECT to_jsonb(s)::text FROM deep_compute_submission s")
        ).scalar_one()
    with repository.engine.begin() as connection:
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    repository.verify_schema()
    assert retained_rows(repository) == before
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT (to_jsonb(s)-'submission_id')::text "
                    "FROM deep_compute_submission s"
                )
            ).scalar_one()
            == dispatch
        )
        assert connection.execute(
            text("SELECT submission_id IS NOT NULL FROM deep_compute_submission")
        ).scalar_one()
        assert (
            connection.execute(text("SELECT failure_count FROM deep_job")).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 0
        )
