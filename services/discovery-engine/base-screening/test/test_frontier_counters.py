from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from base_screening.repository import Repository
from base_screening.schema import SCHEMA_HEAD

_TOTALS = """
    SELECT state, sum(item_count)::bigint AS total FROM (
        SELECT state, item_count FROM crawler_frontier_state_stat
        UNION ALL
        SELECT state, item_delta FROM crawler_frontier_state_delta
    ) contributions GROUP BY state HAVING sum(item_count) <> 0
"""


@pytest.fixture
def engine() -> Generator[Engine]:
    url = os.getenv("AELEV_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AELEV_TEST_DATABASE_URL is required for PostgreSQL integration")
    value = create_engine(url)
    with value.connect() as connection:
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == SCHEMA_HEAD
        )
    try:
        yield value
    finally:
        value.dispose()


def _totals(connection: Connection) -> dict[str, int]:
    return {str(row.state): int(row.total) for row in connection.execute(text(_TOTALS))}


def _assert_exact(connection: Connection) -> None:
    canonical = {
        str(row.state): int(row.total)
        for row in connection.execute(
            text("SELECT state, count(*) AS total FROM frontier_item GROUP BY state")
        )
    }
    assert _totals(connection) == canonical


def _insert(connection: Connection, name: str, state: str = "DISCOVERED") -> None:
    zone_name = name.rsplit(".", maxsplit=1)[-1]
    connection.execute(
        text("""
            INSERT INTO domain_delegation (
                domain_name, zone_name, active, nameservers,
                first_revision_id, last_revision_id, last_operation
            ) VALUES (
                :name, :zone_name, true, ARRAY[]::text[],
                'test', 'test', 'ADDED'
            )
        """),
        {"name": name, "zone_name": zone_name},
    )
    connection.execute(
        text("""
            INSERT INTO frontier_item (frontier_id, domain_name, url, state)
            VALUES (:name, :name, :url, :state)
        """),
        {"name": name, "url": f"https://{name}/", "state": state},
    )
    connection.execute(
        text("""
            INSERT INTO frontier_provenance (
                provenance_id, frontier_id, origin_kind, evidence_ref, active
            ) VALUES (
                :name, :name, 'ZONE_INGESTION_DOMAIN', 'test', true
            )
        """),
        {"name": name},
    )


def test_standby_triage_is_paused_and_activity_requires_running_state(
    engine: Engine,
) -> None:
    worker_id = f"standby-{uuid.uuid4().hex}"
    repository = Repository(os.environ["AELEV_TEST_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT desired_state FROM process_control "
                        "WHERE role = 'triage'"
                    )
                ).scalar_one()
                == "PAUSED"
            )
            connection.execute(
                text("""
                    INSERT INTO process_worker_snapshot (
                        worker_id, role, generation, process_id, heartbeat_at
                    ) VALUES (:worker_id, 'triage', 1, 1, now())
                """),
                {"worker_id": worker_id},
            )
        assert repository.overview()["queue"]["processing_active"] is False

        with engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE process_control SET desired_state = 'RUNNING'
                    WHERE role = 'triage'
                """)
            )
        assert repository.overview()["queue"]["processing_active"] is True
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE process_control SET desired_state = 'PAUSED'
                    WHERE role = 'triage'
                """)
            )
            connection.execute(
                text(
                    "DELETE FROM process_worker_snapshot WHERE worker_id = :worker_id"
                ),
                {"worker_id": worker_id},
            )
        repository.close()


def test_workers_expose_only_fresh_executors_and_valid_leases(
    engine: Engine,
) -> None:
    suffix = uuid.uuid4().hex
    stale_domain = f"stale-{suffix}.example.com"
    idle_domain = f"idle-{suffix}.example.com"
    busy_domain = f"busy-{suffix}.example.com"
    stale_worker = f"stale-{suffix}"
    idle_worker = f"idle-{suffix}"
    busy_worker = f"busy-{suffix}"
    repository = Repository(os.environ["AELEV_TEST_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            for domain in (stale_domain, idle_domain, busy_domain):
                _insert(connection, domain)
            connection.execute(
                text("""
                    UPDATE frontier_item
                    SET state = 'RUNNING', worker_id = :worker_id,
                        lease_expires_at = now() + interval '2 minutes'
                    WHERE frontier_id = :frontier_id
                """),
                {"worker_id": busy_worker, "frontier_id": busy_domain},
            )
            connection.execute(
                text("""
                    INSERT INTO frontier_worker (
                        worker_id, heartbeat_at, current_frontier_id, draining
                    ) VALUES
                        (:stale_worker, now() - interval '10 minutes',
                         :stale_frontier, false),
                        (:idle_worker, now(), :idle_frontier, false),
                        (:busy_worker, now(), :busy_frontier, false)
                """),
                {
                    "stale_worker": stale_worker,
                    "stale_frontier": stale_domain,
                    "idle_worker": idle_worker,
                    "idle_frontier": idle_domain,
                    "busy_worker": busy_worker,
                    "busy_frontier": busy_domain,
                },
            )

        workers = {item["worker_id"]: item for item in repository.workers()}
        assert stale_worker not in workers
        assert workers[idle_worker]["state"] == "IDLE"
        assert workers[idle_worker]["current_frontier_id"] is None
        assert workers[busy_worker]["state"] == "BUSY"
        assert workers[busy_worker]["current_frontier_id"] == busy_domain

        with pytest.raises(KeyError):
            repository.set_worker_draining(stale_worker, draining=True)
        repository.set_worker_draining(busy_worker, draining=True)
        workers = {item["worker_id"]: item for item in repository.workers()}
        assert workers[busy_worker]["state"] == "DRAINING"

        repository.unregister_worker(idle_worker)
        assert idle_worker not in {item["worker_id"] for item in repository.workers()}
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM frontier_worker WHERE worker_id = ANY(:workers)"),
                {"workers": [stale_worker, idle_worker, busy_worker]},
            )
            connection.execute(
                text(
                    "DELETE FROM frontier_provenance "
                    "WHERE frontier_id = ANY(:frontier_ids)"
                ),
                {"frontier_ids": [stale_domain, idle_domain, busy_domain]},
            )
            connection.execute(
                text(
                    "DELETE FROM frontier_item WHERE frontier_id = ANY(:frontier_ids)"
                ),
                {"frontier_ids": [stale_domain, idle_domain, busy_domain]},
            )
            connection.execute(
                text("DELETE FROM domain_delegation WHERE domain_name = ANY(:domains)"),
                {"domains": [stale_domain, idle_domain, busy_domain]},
            )
        repository.close()


def test_operator_route_decisions_do_not_change_automatic_triage_progress(
    engine: Engine,
) -> None:
    scope = f"operator-progress-{uuid.uuid4().hex}.example.com"
    repository = Repository(os.environ["AELEV_TEST_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            _insert(connection, scope)
        progress_before = repository.overview()["triage_progress"]

        repository.record_operator_decision(
            scope,
            actor_id="operator",
            idempotency_key=f"reject-{scope}",
            action="REJECT",
            rationale="",
        )
        assert repository.overview()["triage_progress"] == progress_before

        repository.record_operator_decision(
            scope,
            actor_id="operator",
            idempotency_key=f"accept-{scope}",
            action="ACCEPT",
            rationale="",
        )
        assert repository.overview()["triage_progress"] == progress_before
    finally:
        repository.close()


def test_frontier_counters_allow_claim_during_uncommitted_ingestion(
    engine: Engine,
) -> None:
    scope = f"{uuid.uuid4().hex}.example.com"
    with engine.begin() as connection:
        _insert(connection, scope)
    url = os.environ["AELEV_TEST_DATABASE_URL"]
    repository = Repository(url)
    repository_engine = repository._engine  # pyright: ignore[reportPrivateUsage]
    try:
        # Pin a short lock timeout to the repository pool's single idle connection.
        with repository_engine.begin() as connection:
            connection.execute(text("SET lock_timeout = '500ms'"))
            connection.execute(text("SET statement_timeout = '5s'"))
        with engine.connect() as ingestion:
            transaction = ingestion.begin()
            for number in range(100):
                _insert(ingestion, f"{number}-{scope}")
            # The transaction has written DISCOVERED but is still uncommitted.
            # The old global row counter makes this claim fail on lock_timeout.
            lease = repository.claim_frontier(
                worker_id=scope,
                lease_seconds=120,
                domain_name_scope=scope,
            )
            assert lease is not None and lease.frontier_id == scope
            assert lease.attempt_count == 1
            with repository_engine.connect() as reader:
                _assert_exact(reader)
                assert (
                    reader.execute(
                        text(
                            "SELECT count(DISTINCT backend_pid) "
                            "FROM crawler_frontier_state_delta"
                        )
                    ).scalar_one()
                    >= 1
                )
            transaction.commit()
        with engine.connect() as connection:
            _assert_exact(connection)
        assert (
            repository.claim_frontier(
                worker_id=f"second-{scope}",
                lease_seconds=120,
                domain_name_scope=scope,
            )
            is None
        )
        with engine.connect() as connection:
            expected = _totals(connection)
        assert repository.overview()["frontier_by_state"] == expected
    finally:
        repository_engine.dispose()


def test_frontier_counters_rollback_negative_deltas_and_noop(engine: Engine) -> None:
    scope = f"{uuid.uuid4().hex}.example.com"
    with engine.begin() as connection:
        _insert(connection, scope)
        connection.execute(text("SELECT aelev_compact_frontier_state_stat()"))
    with engine.connect() as writer, engine.connect() as reader:
        original = _totals(reader)
        reader.rollback()
        transaction = writer.begin()
        writer.execute(
            text("UPDATE frontier_item SET state='RUNNING' WHERE frontier_id=:id"),
            {"id": scope},
        )
        _assert_exact(writer)
        assert _totals(reader) == original
        assert (
            writer.execute(
                text(
                    "SELECT item_delta FROM crawler_frontier_state_delta "
                    "WHERE backend_pid=pg_backend_pid() AND state='DISCOVERED'"
                )
            ).scalar_one()
            == -1
        )
        transaction.rollback()
        _assert_exact(writer)
        assert _totals(writer) == original
        writer.rollback()
        reader.rollback()
        with writer.begin():
            writer.execute(
                text("UPDATE frontier_item SET state=state WHERE frontier_id=:id"),
                {"id": scope},
            )
            assert (
                writer.execute(
                    text("SELECT count(*) FROM crawler_frontier_state_delta")
                ).scalar_one()
                == 0
            )
            writer.execute(
                text("DELETE FROM frontier_provenance WHERE frontier_id=:id"),
                {"id": scope},
            )
            writer.execute(
                text("DELETE FROM frontier_item WHERE frontier_id=:id"), {"id": scope}
            )
            _assert_exact(writer)
        reader.rollback()
        _assert_exact(reader)


def test_frontier_counter_compaction_preserves_old_reader_snapshot(
    engine: Engine,
) -> None:
    scope = f"{uuid.uuid4().hex}.example.com"
    with engine.begin() as connection:
        _insert(connection, scope)
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as reader:
        original = _totals(reader)
        with engine.begin() as writer:
            writer.execute(
                text("UPDATE frontier_item SET state='RECHECK' WHERE frontier_id=:id"),
                {"id": scope},
            )
            _assert_exact(writer)
            writer.execute(text("SELECT aelev_compact_frontier_state_stat()"))
            _assert_exact(writer)
            assert (
                writer.execute(
                    text("SELECT count(*) FROM crawler_frontier_state_delta")
                ).scalar_one()
                == 0
            )
        assert _totals(reader) == original
        _assert_exact(reader)
        reader.rollback()
        _assert_exact(reader)
        assert _totals(reader) != original
    with engine.begin() as connection:
        # Reusing a backend after compaction starts from zero, with no double count.
        connection.execute(
            text("UPDATE frontier_item SET state='SKIP' WHERE frontier_id=:id"),
            {"id": scope},
        )
        _assert_exact(connection)
        connection.execute(text("SELECT aelev_compact_frontier_state_stat()"))
        _assert_exact(connection)
