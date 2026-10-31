from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest
from postgres_fixture import isolated_database
from sqlalchemy import Connection, Engine, event, text

from base_screening.repository import Repository


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


def test_processing_counts_technical_results_in_the_same_rolling_window(
    database: Connection,
) -> None:
    for name, state, age in (
        ("incoming", "DISCOVERED", "0 hours"),
        ("retry", "RETRY_SCHEDULED", "0 hours"),
        ("blocked", "BLOCKED", "0 hours"),
        ("technical", "RECHECK", "0 hours"),
        ("skip", "SKIP", "0 hours"),
        ("old", "SKIP", "2 hours"),
        ("yesterday", "BLOCKED", "25 hours"),
        ("removed", "SKIP", "0 hours"),
    ):
        database.execute(
            text("""
                INSERT INTO domain_delegation(
                    domain_name, zone_name, active, nameservers,
                    first_revision_id, last_revision_id, last_operation
                ) VALUES (:name, 'gov', :active, ARRAY[]::text[], 'test','test','ADDED')
            """),
            {"name": name + ".gov", "active": name != "removed"},
        )
        database.execute(
            text("""
                INSERT INTO frontier_item(
                    frontier_id, domain_name, url, state, updated_at
                ) VALUES (:name, :domain, :url, :state, now() - CAST(:age AS interval))
            """),
            {
                "name": name,
                "domain": name + ".gov",
                "url": f"https://{name}.gov/",
                "state": state,
                "age": age,
            },
        )
        database.execute(
            text("""
                INSERT INTO frontier_provenance(
                    provenance_id, frontier_id, origin_kind, evidence_ref, active
                ) VALUES (:name, :name, 'ZONE_INGESTION_DOMAIN', 'test', true)
            """),
            {"name": name},
        )
    database.commit()
    repo = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        progress = repo.overview()["processing_progress"]
        assert progress["rejected_last_hour"] == 3
        assert progress["rejected_last_24_hours"] == 4
        assert progress["completed_last_hour"] == (
            progress["forwarded_last_hour"] + progress["rejected_last_hour"]
        )
        assert progress["completed_last_24_hours"] == 4
        assert repo.overview()["triage_progress"]["completed_last_hour"] == 0

        # Claiming an old SKIP retains its old completion time and route.
        database.execute(
            text("""
            UPDATE frontier_item SET skip_recheck_stage='RECHECK10', state='RUNNING',
                updated_at=now() WHERE frontier_id='old'
        """)
        )
        database.commit()
        assert repo.overview()["processing_progress"] == progress

        # Completing its recheck now counts it once in the hour.
        database.execute(
            text("""
            UPDATE frontier_item SET state='SKIP', updated_at=now()
            WHERE frontier_id='old'
        """)
        )
        database.commit()
        progress = repo.overview()["processing_progress"]
        assert progress["completed_last_hour"] == 4
        assert progress["completed_last_24_hours"] == 4
    finally:
        repo.close()


def test_route_summary_materializes_dispatch_flag_once(database: Connection) -> None:
    repo = Repository(database.engine.url.render_as_string(hide_password=False))
    queries: list[tuple[str, Any]] = []

    def capture(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if "AS forwarded_last_hour" in statement:
            queries.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", capture)
    try:
        try:
            assert repo.overview()["queue"]["depth"] == 0
        finally:
            event.remove(Engine, "before_cursor_execute", capture)
        assert len(queries) == 1
        statement, parameters = queries[0]
        plan = database.exec_driver_sql(
            "EXPLAIN (FORMAT JSON) " + statement, parameters
        ).scalar_one()
        pending: list[dict[str, Any]] = [plan[0]["Plan"]]
        scans = 0
        while pending:
            node = pending.pop()
            scans += int(
                node["Node Type"] == "CTE Scan" and node.get("CTE Name") == "routed"
            )
            pending.extend(node.get("Plans", []))
        assert scans == 1
    finally:
        repo.close()
