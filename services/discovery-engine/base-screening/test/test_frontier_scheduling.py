from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from base_screening.repository import Repository
from base_screening.schema import metadata


def test_claim_lanes_keep_due_times_provenance_and_skip_locked() -> None:
    database_url = os.getenv("AELEV_TEST_DATABASE_URL")
    if database_url is None:
        pytest.skip("AELEV_TEST_DATABASE_URL is required for PostgreSQL integration")
    engine = create_engine(database_url)
    metadata.create_all(engine)
    scope = f"{uuid.uuid4().hex}.example.com"
    states = [
        ("new", "DISCOVERED", 25, True, -1),
        ("retry", "RECHECK", 100, True, -1),
        ("future", "SKIP", 100, True, 3600),
        ("inactive", "DISCOVERED", 150, False, -1),
        ("expired", "RUNNING", 100, True, -1),
    ]
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO process_control(role,desired_state) "
                "VALUES('triage','RUNNING') "
                "ON CONFLICT(role) DO NOTHING"
            )
        )
        connection.execute(
            text("""
                INSERT INTO domain_delegation (
                    domain_name, zone_name, active, nameservers,
                    first_revision_id, last_revision_id, last_operation
                ) VALUES (
                    :domain, 'com', true, ARRAY[]::text[],
                    'test', 'test', 'ADDED'
                )
            """),
            {"domain": scope},
        )
        for name, state, priority, active, seconds in states:
            connection.execute(
                text("""
                INSERT INTO frontier_item (frontier_id, domain_name, url, state,
                    priority, next_attempt_at, lease_expires_at)
                VALUES (:id, :domain, :url, :state, :priority,
                    now() + make_interval(secs => :seconds),
                    now() + make_interval(secs => :seconds))
            """),
                {
                    "id": f"{scope}-{name}",
                    "domain": scope,
                    "url": f"https://{scope}/{name}",
                    "state": state,
                    "priority": priority,
                    "seconds": seconds,
                },
            )
            connection.execute(
                text("""
                INSERT INTO frontier_provenance
                    (provenance_id, frontier_id, origin_kind, evidence_ref, active)
                VALUES (
                    :id, :id, 'ZONE_INGESTION_DOMAIN', 'test', :active
                )
            """),
                {"id": f"{scope}-{name}", "active": active},
            )
    repository = Repository(database_url)
    with engine.begin() as locked:
        locked.execute(
            text("SELECT 1 FROM frontier_item WHERE frontier_id = :id FOR UPDATE"),
            {"id": f"{scope}-expired"},
        )
        first = repository.claim_frontier(
            worker_id=f"{scope}-one",
            lease_seconds=30,
            domain_name_scope=scope,
            prefer_discovered=True,
        )
        assert first is not None and first.frontier_id == f"{scope}-new"
        assert first.queue_age_ms >= 0
        second = repository.claim_frontier(
            worker_id=f"{scope}-two",
            lease_seconds=30,
            domain_name_scope=scope,
            prefer_discovered=False,
        )
        assert second is not None and second.frontier_id == f"{scope}-retry"
        assert (
            repository.claim_frontier(
                worker_id=f"{scope}-three",
                lease_seconds=30,
                domain_name_scope=scope,
            )
            is None
        )
    expired = repository.claim_frontier(
        worker_id=f"{scope}-four",
        lease_seconds=30,
        domain_name_scope=scope,
    )
    assert expired is not None and expired.frontier_id == f"{scope}-expired"
