"""Technical retries and delegation changes never create thematic labels."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import cast
from unittest.mock import Mock

import httpx
import pytest
from postgres_fixture import isolated_database
from sqlalchemy import Connection, event, text
from sqlalchemy.exc import OperationalError

from base_screening.contracts import DeltaBatch, DeltaChange
from base_screening.repository import Repository, TriageResult
from base_screening.technical_recheck_projection import rebuild_schedule
from base_screening.technical_rechecks import technical_recheck_progress
from base_screening.triage import DomainTriager, GatewayError, TriageWorker

YEAR = 31_536_000


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


@pytest.fixture
def repository(database: Connection) -> Generator[Repository]:
    repo = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        yield repo
    finally:
        repo._engine.dispose()  # pyright: ignore[reportPrivateUsage]


def worker(repository: Repository, *, interval: int = YEAR) -> TriageWorker:
    return TriageWorker(
        repository,
        cast(DomainTriager, None),
        worker_id="test",
        lease_seconds=30,
        max_attempts=3,
        retry_seconds=300,
        recheck_seconds=1000,
        technical_recheck_seconds=interval,
    )


@pytest.mark.parametrize(
    "error",
    [GatewayError("EGRESS_UPSTREAM_TIMEOUT"), httpx.ConnectError("failed")],
)
def test_domain_failure_has_short_retry_then_deferred_recheck(error: Exception) -> None:
    item = worker(cast(Repository, None))
    assert item._failure(error, 1)[0] == "RETRY_SCHEDULED"  # pyright: ignore[reportPrivateUsage]
    assert item._failure(error, 3)[0] == "RECHECK"  # pyright: ignore[reportPrivateUsage]


def test_startup_recovery_retries_database_failure_without_crashing_or_leaking(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = Mock()
    repo.defer_exhausted_frontier.side_effect = [
        OperationalError("secret SQL", {}, Exception("secret detail")),
        1,
        0,
    ]
    repo.claim_frontier.return_value = None
    item = worker(cast(Repository, repo))
    assert item.run_once() is False
    assert item.run_once() is True
    assert item.run_once() is False
    assert item.run_once() is False
    assert repo.defer_exhausted_frontier.call_count == 3
    assert "secret" not in caplog.text
    assert "technical_recheck_recovery_deferred" in caplog.text


@pytest.mark.parametrize(
    "code",
    [
        "EGRESS_GATEWAY_UNAVAILABLE",
        "EGRESS_CONCURRENCY_LIMIT",
        "EGRESS_IDENTITY_CONCURRENCY_LIMIT",
    ],
)
def test_shared_gateway_failure_does_not_exhaust_domain(code: str) -> None:
    item = worker(cast(Repository, None))
    assert item._failure(GatewayError(code), 999) == (  # pyright: ignore[reportPrivateUsage]
        "RETRY_SCHEDULED",
        code,
        True,
    )


@pytest.mark.parametrize(
    "code,state",
    [(404, "RECHECK"), (410, "RECHECK"), (403, "BLOCKED"), (500, "RECHECK")],
)
def test_http_response_is_not_a_thematic_rejection(code: int, state: str) -> None:
    response = httpx.Response(
        code, request=httpx.Request("GET", "https://example.com/")
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        response.raise_for_status()
    assert worker(cast(Repository, None))._failure(error.value, 3)[0] == state  # pyright: ignore[reportPrivateUsage]


def test_dns_absence_is_scheduled_but_security_block_is_not() -> None:
    item = worker(cast(Repository, None))
    assert item._failure(GatewayError("EGRESS_DNS_NOT_FOUND"), 1)[0] == "RECHECK"  # pyright: ignore[reportPrivateUsage]
    assert item._failure(GatewayError("EGRESS_PRIVATE_ADDRESS"), 3)[0] == "BLOCKED"  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ValueError, match="positive"):
        worker(cast(Repository, None), interval=0)


def test_projection_counts_domains_once_and_excludes_model_rechecks(
    database: Connection,
) -> None:
    database.execute(
        text("""
        INSERT INTO frontier_item(frontier_id,url,domain_name,state,
                                  next_attempt_at,last_reason_code)
        VALUES ('one','https://example.com/','example.com','RECHECK',
                now()+interval '1 year','TECHNICAL_RECHECK_DEFERRED'),
               ('two','https://example.com/section','example.com','RECHECK',
                now()+interval '2 years','TECHNICAL_RECHECK_DEFERRED'),
               ('model','https://model.com/','model.com','RECHECK',
                now()+interval '1 day','POLICY_SUBJECT_UNCERTAIN')
    """)
    )
    progress = technical_recheck_progress(database)
    assert progress["scheduled_domains"] == 1
    assert (
        progress["next_attempt_at"]
        == database.execute(
            text("SELECT next_attempt_at FROM frontier_item WHERE frontier_id='one'")
        ).scalar_one()
    )


def test_compact_schedule_tracks_updates_and_transaction_rollback(
    database: Connection,
) -> None:
    add(database, "schedule")
    database.execute(
        text("""
        UPDATE frontier_item SET state='RECHECK',
            last_reason_code='TECHNICAL_RECHECK_DEFERRED',
            next_attempt_at=now()+interval '1 year'
        WHERE frontier_id='schedule'
    """)
    )
    database.commit()
    assert technical_recheck_progress(database)["scheduled_domains"] == 1
    database.execute(
        text("""
        UPDATE frontier_item SET domain_name='changed.gov',
            next_attempt_at=now()+interval '2 years'
        WHERE frontier_id='schedule'
    """)
    )
    row = (
        database.execute(
            text("""
        SELECT domain_name,next_attempt_at FROM crawler_technical_recheck_schedule
        WHERE frontier_id='schedule'
    """)
        )
        .mappings()
        .one()
    )
    assert row["domain_name"] == "changed.gov"
    assert (
        row["next_attempt_at"]
        == database.execute(
            text(
                "SELECT next_attempt_at FROM frontier_item WHERE frontier_id='schedule'"
            )
        ).scalar_one()
    )
    database.rollback()
    assert (
        database.execute(
            text("SELECT domain_name FROM crawler_technical_recheck_schedule")
        ).scalar_one()
        == "schedule.com"
    )
    database.execute(
        text("""
        UPDATE frontier_item SET last_reason_code='POLICY_SUBJECT_UNCERTAIN'
        WHERE frontier_id='schedule'
    """)
    )
    assert technical_recheck_progress(database)["scheduled_domains"] == 0
    database.rollback()
    database.execute(
        text("UPDATE frontier_item SET state='RUNNING' WHERE frontier_id='schedule'")
    )
    assert technical_recheck_progress(database)["scheduled_domains"] == 0
    database.rollback()
    assert technical_recheck_progress(database)["scheduled_domains"] == 1


def test_compact_schedule_rebuild_uses_canonical_source_only(
    database: Connection,
) -> None:
    add(database, "schedule")
    database.execute(
        text("""
        UPDATE frontier_item SET state='RECHECK',
            last_reason_code='TECHNICAL_RECHECK_DEFERRED'
        WHERE frontier_id='schedule'
    """)
    )
    database.execute(text("DELETE FROM crawler_technical_recheck_schedule"))
    assert technical_recheck_progress(database)["scheduled_domains"] == 0
    rebuild_schedule(database)
    assert technical_recheck_progress(database)["scheduled_domains"] == 1
    assert (
        database.execute(
            text("SELECT state FROM frontier_item WHERE frontier_id='schedule'")
        ).scalar_one()
        == "RECHECK"
    )


def add(
    database: Connection, name: str, *, state: str = "DISCOVERED", active: bool = True
) -> None:
    database.execute(
        text("""
        INSERT INTO domain_delegation(
            domain_name,zone_name,active,nameservers,
            first_revision_id,last_revision_id,last_operation)
        VALUES (:domain,'com',:active,ARRAY['ns.example.com'],
                'test-revision','test-revision','ADDED')
    """),
        {"domain": f"{name}.com", "active": active},
    )
    database.execute(
        text("""
        INSERT INTO frontier_item(
            frontier_id,url,domain_name,state,attempt_count,last_reason_code)
        VALUES (:id,:url,:domain,:state,3,'EGRESS_UPSTREAM_TIMEOUT')
    """),
        {
            "id": name,
            "url": f"https://{name}.com/",
            "domain": f"{name}.com",
            "state": state,
        },
    )
    database.execute(
        text("""
        INSERT INTO frontier_provenance(
            provenance_id,frontier_id,origin_kind,evidence_ref,active)
        VALUES (:id,:frontier,'ZONE_INGESTION_DOMAIN','test-delta',:active)
    """),
        {"id": name + "-provenance", "frontier": name, "active": active},
    )


def test_recheck_schedule_is_durable_and_restarts_its_budget(
    database: Connection, repository: Repository
) -> None:
    add(database, "unavailable")
    database.commit()
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None
    # Scheduling uses PostgreSQL time; the Docker VM and test host may drift.
    before = database.execute(text("SELECT clock_timestamp()")).scalar_one()
    repository.fail_frontier(
        lease,
        worker_id="test",
        state="RECHECK",
        reason_code="EGRESS_UPSTREAM_TIMEOUT",
        retry_seconds=YEAR,
        policy_version="unavailable",
    )
    row = (
        database.execute(
            text(
                "SELECT state,attempt_count,next_attempt_at,last_reason_code,"
                "triage_reason_codes FROM frontier_item"
            )
        )
        .mappings()
        .one()
    )
    assert row["state"] == "RECHECK" and row["attempt_count"] == 0
    assert (
        before + timedelta(seconds=YEAR)
        <= row["next_attempt_at"]
        <= database.execute(text("SELECT clock_timestamp()")).scalar_one()
        + timedelta(seconds=YEAR)
    )
    assert row["triage_reason_codes"] == [
        "TECHNICAL_RECHECK_DEFERRED",
        "EGRESS_UPSTREAM_TIMEOUT",
    ]
    assert repository.claim_frontier(worker_id="test", lease_seconds=30) is None
    assert technical_recheck_progress(database)["scheduled_domains"] == 1
    assert (
        database.execute(
            text("SELECT count(*) FROM frontier_policy_decision")
        ).scalar_one()
        == 0
    )
    database.execute(
        text("UPDATE frontier_item SET next_attempt_at=now()-interval '1s'")
    )
    database.commit()
    next_lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert next_lease is not None and next_lease.attempt_count == 1


def test_gateway_failure_refunds_attempt(
    database: Connection, repository: Repository
) -> None:
    add(database, "gateway")
    database.execute(text("UPDATE frontier_item SET attempt_count=0"))
    database.commit()
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None and lease.attempt_count == 1
    repository.fail_frontier(
        lease,
        worker_id="test",
        state="RETRY_SCHEDULED",
        reason_code="EGRESS_GATEWAY_UNAVAILABLE",
        retry_seconds=300,
        policy_version="unavailable",
        consume_attempt=False,
    )
    assert (
        database.execute(text("SELECT attempt_count FROM frontier_item")).scalar_one()
        == 0
    )


@pytest.mark.parametrize(
    "code",
    [
        "EGRESS_GATEWAY_UNAVAILABLE",
        "EGRESS_CONCURRENCY_LIMIT",
        "EGRESS_IDENTITY_CONCURRENCY_LIMIT",
    ],
)
@pytest.mark.parametrize("previous_attempts", [0, 2])
def test_worker_gateway_failure_retries_without_spending_domain_attempt(
    database: Connection,
    repository: Repository,
    code: str,
    previous_attempts: int,
) -> None:
    add(database, "gateway")
    database.execute(
        text("UPDATE frontier_item SET attempt_count=:attempts"),
        {"attempts": previous_attempts},
    )
    database.commit()
    triager = Mock(spec=DomainTriager)
    triager.triage.side_effect = GatewayError(code)
    item = TriageWorker(
        repository,
        cast(DomainTriager, triager),
        worker_id="test",
        lease_seconds=30,
        max_attempts=3,
        retry_seconds=300,
        recheck_seconds=1000,
    )
    before = database.execute(text("SELECT clock_timestamp()")).scalar_one()
    database.commit()
    try:
        assert item.run_once() is True
        row = (
            database.execute(
                text("""
                SELECT state, attempt_count, next_attempt_at, last_reason_code,
                       worker_id, lease_expires_at, processing_completed_at,
                       clock_timestamp() AS measured_at
                FROM frontier_item WHERE frontier_id='gateway'
            """)
            )
            .mappings()
            .one()
        )
        assert row["state"] == "RETRY_SCHEDULED"
        assert row["attempt_count"] == previous_attempts
        assert row["last_reason_code"] == code
        assert before + timedelta(seconds=300) <= row["next_attempt_at"]
        assert row["next_attempt_at"] <= row["measured_at"] + timedelta(seconds=300)
        assert row["worker_id"] is None and row["lease_expires_at"] is None
        assert row["processing_completed_at"] is None
        assert repository.claim_frontier(worker_id="test", lease_seconds=30) is None
    finally:
        item.close()


def test_exhausted_recovery_is_bounded_and_excludes_removed_origins(
    database: Connection, repository: Repository
) -> None:
    for name in ("one", "two", "removed"):
        add(database, name, state="EXHAUSTED", active=name != "removed")
    database.commit()
    assert repository.defer_exhausted_frontier(recheck_seconds=YEAR, batch_size=1) == 1
    assert repository.defer_exhausted_frontier(recheck_seconds=YEAR, batch_size=1) == 1
    assert repository.defer_exhausted_frontier(recheck_seconds=YEAR, batch_size=1) == 0
    states = dict(
        database.execute(text("SELECT frontier_id,state FROM frontier_item"))
        .tuples()
        .all()
    )
    assert states == {
        "one": "RECHECK",
        "two": "RECHECK",
        "removed": "EXHAUSTED",
    }
    assert technical_recheck_progress(database)["scheduled_domains"] == 2


def delta(database: Connection, operation: str, domain: str = "example.com") -> str:
    batch = DeltaBatch(
        "test",
        "test",
        "test",
        "test",
        "test-" + operation,
        "com",
        "test",
        "test",
        None,
        None,
        0,
        True,
        (
            DeltaChange(
                domain,
                operation,
                () if operation == "REMOVED" else ("ns1.example.com",),
            ),
        ),
        b"{}",
    )
    Repository._apply_changes(database, batch)  # pyright: ignore[reportPrivateUsage]
    database.commit()
    return str(
        database.execute(
            text("SELECT frontier_id FROM frontier_item WHERE url=:url"),
            {"url": f"https://{domain}/"},
        ).scalar_one()
    )


def result() -> TriageResult:
    return TriageResult(
        "SKIP",
        "test:1",
        ("TEST",),
        "https://example.com/",
        "HTTPS",
        "text/html",
        100,
        "sha256:" + "a" * 64,
        None,
        datetime.now(UTC),
        {
            "extractor_version": "test",
            "hostname_labels": ["example", "com"],
            "content_type": "text/html",
            "machine_readable": False,
            "truncated": False,
            "latest_content_date": None,
            "content_age_years": None,
            "last_change_interval_hours": None,
            "unchanged_for_days": None,
        },
    )


def test_removal_fences_late_result_and_reintroduction_restores_same_address(
    database: Connection, repository: Repository
) -> None:
    frontier = delta(database, "ADDED")
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None
    delta(database, "REMOVED")
    row = (
        database.execute(
            text(
                "SELECT state,worker_id,lease_expires_at,next_attempt_at "
                "FROM frontier_item"
            )
        )
        .mappings()
        .one()
    )
    assert row == {
        "state": "DELEGATION_REMOVED",
        "worker_id": None,
        "lease_expires_at": None,
        "next_attempt_at": None,
    }
    with pytest.raises(ValueError, match="not owned"):
        repository.finish_triage(
            lease, worker_id="test", result=result(), recheck_seconds=YEAR
        )
    assert (
        database.execute(text("SELECT count(*) FROM frontier_feature_set")).scalar_one()
        == 0
    )
    assert repository.claim_frontier(worker_id="test", lease_seconds=30) is None
    assert delta(database, "REINTRODUCED") == frontier
    assert database.execute(
        text("SELECT active,generation FROM domain_delegation")
    ).one() == (True, 2)
    next_lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert next_lease is not None and next_lease.attempt_count == 1


def test_claim_excludes_stale_link_only_page_under_active_delegation(
    database: Connection, repository: Repository
) -> None:
    authoritative_frontier = delta(database, "ADDED")
    database.execute(
        text("""
            INSERT INTO frontier_item(frontier_id,url,domain_name,state)
            VALUES ('stale-link','https://example.com/page','example.com','DISCOVERED')
        """)
    )
    database.execute(
        text("""
            INSERT INTO frontier_provenance(
                provenance_id,frontier_id,origin_kind,evidence_ref,active
            ) VALUES (
                'stale-link','stale-link','OBSERVED_LINK','racing-observation',true
            )
        """)
    )
    database.commit()

    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None and lease.frontier_id == authoritative_frontier
    assert repository.claim_frontier(worker_id="second", lease_seconds=30) is None


def test_nameserver_change_wakes_deferred_recheck(
    database: Connection, repository: Repository
) -> None:
    delta(database, "ADDED")
    database.execute(
        text(
            "UPDATE frontier_item SET state='RECHECK',attempt_count=3,"
            "next_attempt_at=now()+interval '1 year'"
        )
    )
    database.commit()
    delta(database, "NAMESERVERS_CHANGED")
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None and lease.attempt_count == 1


def test_success_clears_previous_failures_for_future_recheck(
    database: Connection, repository: Repository
) -> None:
    delta(database, "ADDED")
    database.execute(text("UPDATE frontier_item SET attempt_count=2"))
    database.commit()
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None and lease.attempt_count == 3
    repository.finish_triage(
        lease, worker_id="test", result=result(), recheck_seconds=YEAR
    )
    assert (
        database.execute(text("SELECT attempt_count FROM frontier_item")).scalar_one()
        == 0
    )


def test_parallel_pages_linking_to_each_other_do_not_deadlock(
    database: Connection,
    repository: Repository,
) -> None:
    delta(database, "ADDED")
    delta(database, "ADDED", "other.com")
    leases = [
        repository.claim_frontier(
            worker_id=name,
            lease_seconds=30,
            domain_name_scope=name,
        )
        for name in ("example.com", "other.com")
    ]
    assert all(lease is not None for lease in leases)
    barrier = Barrier(2)

    def after_lock(*args: object) -> None:
        statement = str(args[2])
        if (
            "SELECT frontier_id FROM frontier_item" in statement
            and "FOR NO KEY UPDATE" in statement
        ):
            barrier.wait(timeout=5)

    engine = repository._engine  # pyright: ignore[reportPrivateUsage]
    event.listen(engine, "after_cursor_execute", after_lock)

    def finish(index: int) -> None:
        lease = leases[index]
        assert lease is not None
        repository.finish_triage(
            lease,
            worker_id=lease.domain_name,
            result=replace(
                result(),
                resolved_url=lease.url,
            ),
            recheck_seconds=YEAR,
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(finish, (0, 1)))
    finally:
        event.remove(engine, "after_cursor_execute", after_lock)
    assert (
        database.execute(text("SELECT count(*) FROM frontier_feature_set")).scalar_one()
        == 2
    )
