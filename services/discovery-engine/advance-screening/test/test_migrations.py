"""Run only against an explicitly supplied disposable test database."""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url

from advance_screening.repository import Repository
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def migrated() -> Iterator[Repository]:
    url = os.environ.get("AELEV_ASC_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AELEV_ASC_TEST_DATABASE_URL requires disposable PostgreSQL")
    admin = create_engine(url)
    schema = "asc_migrations_" + uuid.uuid4().hex
    with admin.begin() as connection:
        assert (
            connection.execute(text("SELECT current_database()")).scalar_one()
            == "test_ass"
        )
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    local_url = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    engine = create_engine(local_url)
    try:
        yield from migration_fixture(
            engine, local_url.render_as_string(hide_password=False)
        )
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def migration_fixture(engine: Engine, url: str) -> Iterator[Repository]:
    """Preserve the historical upgrade check inside one isolated schema."""
    with engine.begin() as connection:
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "20261016_0007")
        connection.execute(
            text(
                """
            INSERT INTO stage_job(
                job_id, frontier_id, generation, stage, state, context,
                result, outcome, finished_at)
            VALUES ('test-reject','page-reject',1,'SCREENING','COMPLETED',
                    '{}','{}','REJECT',now()),
                   ('test-accept','page-accept',1,'SCREENING','COMPLETED','{}','{}','ACCEPT',now()),
                   ('test-cancelled','page-cancelled',1,'SCREENING','CANCELLED','{}','{}','ACCEPT',now()),
                   ('test-pending','page-pending',1,'SCREENING','PENDING','{}',NULL,NULL,NULL)
                """,
            ),
        )
        command.upgrade(cfg, "head")
    repository = Repository(url)
    try:
        yield repository
    finally:
        repository.close()


def test_fresh_schema_and_passive_roles_preserve_jobs(migrated: Repository) -> None:
    migrated.verify_schema()
    overview = migrated.processes.overview()
    assert {item["desired_state"] for item in overview["processes"]} == {"PAUSED"}  # type: ignore[union-attr]
    assert migrated.details("test-pending")["state"] == "PENDING"
    assert migrated.details("test-cancelled")["result"] == {}


def test_counts_and_windows_share_owned_snapshot(migrated: Repository) -> None:
    result = migrated.jobs()
    assert result["filtered_total"] == 4
    assert result["outcomes"] == {
        "accepted": 1,
        "rejected": 1,
        "uncertain": 0,
        "other": 0,
    }
    assert result["activity"]["completed_last_hour"] == 3  # type: ignore[index]
    assert result["progress"]["completed_last_hour"] == 2  # type: ignore[index]
    assert migrated.jobs(selection="pending")["filtered_total"] == 1


def test_delivery_is_readable_without_publisher(migrated: Repository) -> None:
    from aelev_delivery.journal import DeliveryJournal

    status = DeliveryJournal(migrated.engine, migrated.owner).statistics()
    assert status["owner"] == "advance-screening"
    assert status["boundaries"] == []


def test_search_filters_before_pagination_without_changing_global_counts(
    migrated: Repository,
) -> None:
    with migrated.engine.begin() as connection:
        connection.execute(
            text(
                """
            UPDATE stage_job SET context=jsonb_build_object('url',
                CASE WHEN job_id IN ('test-accept','test-reject')
                THEN 'https://Example.org/path?literal=%_'
                ELSE 'https://other.invalid/' END)
                """,
            ),
        )
    try:
        result = migrated.jobs(
            selection="all", search=" example.ORG ", limit=1, offset=1
        )
        assert result["filtered_total"] == 2
        assert len(result["items"]) == 1  # type: ignore[arg-type]
        assert result["outcomes"]["accepted"] == 1  # type: ignore[index]
        assert (
            migrated.jobs(selection="accepted", search="example.org")["filtered_total"]
            == 1
        )
        assert (
            migrated.jobs(active_only=True, search="example.org")["filtered_total"] == 0
        )
        assert migrated.jobs(search="%_")["filtered_total"] == 2
        assert migrated.jobs(search="*.org")["filtered_total"] == 2
        assert migrated.jobs(search="???????.org")["filtered_total"] == 2
        assert (
            migrated.jobs(selection="accepted", search="*.org")["filtered_total"] == 1
        )
        assert migrated.jobs(search="*.org.invalid")["filtered_total"] == 0
        assert migrated.jobs(search=r"path\?literal=%_")["filtered_total"] == 2
        assert migrated.jobs(search=r"\*")["filtered_total"] == 0
        assert migrated.jobs(search="*.org", limit=1, offset=1)["filtered_total"] == 2
        assert len(migrated.jobs(search="*.org", limit=1, offset=1)["items"]) == 1  # type: ignore[arg-type]
        assert migrated.jobs(search="' OR true --")["filtered_total"] == 0
    finally:
        with migrated.engine.begin() as connection:
            connection.execute(text("UPDATE stage_job SET context='{}'::jsonb"))


def test_search_reuses_matches_for_empty_pages_and_keeps_statistics_light(
    migrated: Repository,
) -> None:
    statements: list[str] = []

    def capture(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    with migrated.engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE stage_job SET context=jsonb_build_object('url',
                CASE WHEN job_id IN ('test-accept','test-reject')
                THEN 'https://Example.ORG:8443/path?literal=%_!*'
                ELSE 'https://other.invalid/' END)
        """)
        )
    event.listen(migrated.engine, "before_cursor_execute", capture)
    try:
        result = migrated.jobs(selection="all", search="*.org", limit=1, offset=1)
        assert result["filtered_total"] == 2
        assert len(result["items"]) == 1  # type: ignore[arg-type]
        assert all("filtered_total" not in item for item in result["items"])  # type: ignore[union-attr]
        assert sum("candidates AS MATERIALIZED" in sql for sql in statements) == 1
        page_sql = next(
            sql for sql in statements if "candidates AS MATERIALIZED" in sql
        )
        assert "filtered_page AS MATERIALIZED" in page_sql
        assert "JOIN filtered_page USING(job_id)" in page_sql
        statistics = next(sql for sql in statements if "WITH states AS" in sql)
        assert "context" not in statistics
        assert "candidate_url" not in statistics
        beyond = migrated.jobs(search="*.org", limit=1, offset=200)
        assert beyond["filtered_total"] == 2
        assert beyond["items"] == []
        empty = migrated.jobs(search="*.org.invalid", limit=1)
        assert empty["filtered_total"] == 0
        assert empty["items"] == []
        assert result["outcomes"] == empty["outcomes"]
    finally:
        event.remove(migrated.engine, "before_cursor_execute", capture)
        with migrated.engine.begin() as connection:
            connection.execute(text("UPDATE stage_job SET context='{}'::jsonb"))
