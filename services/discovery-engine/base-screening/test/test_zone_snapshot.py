# pyright: reportPrivateUsage=false
"""Current-zone recovery does not pretend to reconstruct lost event history."""

import json
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from aelev_delivery.journal import ZERO, event_bytes, sha
from postgres_fixture import isolated_database
from sqlalchemy import text

from base_screening.contracts import EXPECTED_TOPIC, KafkaCoordinate, parse_delta_batch
from base_screening.repository import Repository
from base_screening.zone_snapshot import SnapshotReceiver

STAMP = datetime(2026, 10, 5, tzinfo=UTC)
CONTRACT_ROOT = Path(__file__).resolve().parents[1] / "contracts"


def _batch(index: int, operation: str, *, final: bool = False) -> bytes:
    event = json.loads(
        (CONTRACT_ROOT / "examples/DomainDelegationDeltaBatch.json").read_text()
    )
    event["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"revision-one:{index}"))
    event["data"].update(
        delta_batch_id=f"delta:com:revision-one:{index}",
        zone_name="com",
        revision_id="revision-one",
        batch_index=index,
        is_last_batch=final,
        changes=[
            {
                "domain_name": "example.com",
                "operation": operation,
                "previous_nameservers": (
                    [] if operation == "ADDED" else ["a.iana-servers.net"]
                ),
                "nameservers": (
                    [] if operation == "REMOVED" else ["a.iana-servers.net"]
                ),
            }
        ],
    )
    event["data"].pop("previous_revision_id", None)
    event["data"].pop("previous_revision_digest", None)
    return json.dumps(event, separators=(",", ":")).encode()


@pytest.fixture
def repository() -> Generator[Repository]:
    generator = isolated_database()
    connection = next(generator)
    repo = Repository(connection.engine.url.render_as_string(hide_password=False))
    try:
        yield repo
    finally:
        repo.close()
        generator.close()


def delta(
    repo: Repository, revision: str, changes: dict[str, str], stamp: datetime
) -> None:
    event = json.loads(
        (CONTRACT_ROOT / "examples/DomainDelegationDeltaBatch.json").read_text()
    )
    event["id"] = str(uuid.uuid4())
    event["time"] = stamp.isoformat()
    event["data"].update(
        recorded_at=stamp.isoformat(),
        zone_name="gov",
        revision_id=revision,
        delta_batch_id=revision,
        batch_index=0,
        is_last_batch=True,
        changes=[
            dict(
                domain_name=name,
                operation=operation,
                previous_nameservers=[],
                nameservers=[] if operation == "REMOVED" else ["ns.example.gov"],
            )
            for name, operation in changes.items()
        ],
    )
    event["data"].pop("previous_revision_id", None)
    event["data"].pop("previous_revision_digest", None)
    raw = json.dumps(event).encode()
    coordinate = KafkaCoordinate(EXPECTED_TOPIC, 0, uuid.uuid4().int % (2**63 - 1))
    repo.accept(parse_delta_batch(raw, coordinate), coordinate)


def snapshot(
    names: list[str], *, size: int = 1, digest: str | None = None
) -> list[bytes]:
    records = [dict(domain_name=name, nameservers=["ns.example.gov"]) for name in names]
    normalized = "".join(name + "\tns.example.gov\n" for name in names).encode()
    packets: list[bytes] = []
    previous = ZERO
    for index in range(max(1, (len(records) + size - 1) // size)):
        part = records[index * size : (index + 1) * size]
        raw = event_bytes(
            "DomainDelegationSnapshot",
            dict(
                snapshot_id="baseline-gov",
                zone_name="gov",
                revision_id="baseline-revision",
                revision_digest=digest or sha(normalized),
                revision_recorded_at=STAMP.isoformat(),
                delegation_count=len(records),
                batch_index=index,
                is_last_batch=(index + 1) * size >= len(records),
                records=part,
                records_digest=sha(
                    json.dumps(part, sort_keys=True, separators=(",", ":")).encode()
                ),
                previous_chunk_digest=previous,
                baseline_only=True,
            ),
            "zone-ingestion",
            stamp=STAMP,
        )
        packets.append(raw)
        previous = sha(raw)
    return packets


def state(repo: Repository) -> str:
    with repo._engine.connect() as connection:
        return str(
            connection.execute(text("SELECT state FROM zone_snapshot_job")).scalar_one()
        )


def drain(receiver: SnapshotReceiver) -> None:
    for _ in range(20):
        if not receiver.work_once():
            return
    pytest.fail("bounded recovery did not finish")


def test_baseline_waits_for_full_verification_and_duplicate_is_idempotent(
    repository: Repository,
) -> None:
    receiver = SnapshotReceiver(repository)
    first, second = snapshot(["a.gov", "b.gov"])
    receiver.accept(first)
    receiver.accept(first)
    assert state(repository) == "RECEIVING"
    assert not receiver.work_once()
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM domain_delegation")
            ).scalar_one()
            == 0
        )
    receiver.accept(second)
    assert state(repository) == "VERIFYING"
    drain(receiver)
    assert state(repository) == "COMPLETE"
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM domain_delegation WHERE active")
            ).scalar_one()
            == 2
        )
    receiver.accept(second)
    assert state(repository) == "COMPLETE"


def test_bad_full_digest_never_applies_and_is_terminal(repository: Repository) -> None:
    receiver = SnapshotReceiver(repository)
    receiver.accept(snapshot(["a.gov"], digest=sha(b"wrong"))[0])
    drain(receiver)
    assert state(repository) == "FAILED_INTEGRITY"
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM domain_delegation")
            ).scalar_one()
            == 0
        )


def test_newer_removal_before_baseline_is_not_resurrected(
    repository: Repository,
) -> None:
    delta(repository, "new-removal", {"a.gov": "REMOVED"}, STAMP + timedelta(days=1))
    receiver = SnapshotReceiver(repository)
    receiver.accept(snapshot(["a.gov"])[0])
    drain(receiver)
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT active FROM domain_delegation WHERE domain_name='a.gov'")
            ).scalar_one()
            is False
        )


def test_delta_during_baseline_is_deferred_then_applied(repository: Repository) -> None:
    receiver = SnapshotReceiver(repository)
    first, second = snapshot(["a.gov", "b.gov"])
    receiver.accept(first)
    delta(repository, "after-baseline", {"a.gov": "REMOVED"}, STAMP + timedelta(days=1))
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM zone_deferred_delta")
            ).scalar_one()
            == 1
        )
    receiver.accept(second)
    drain(receiver)
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT active FROM domain_delegation WHERE domain_name='a.gov'")
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM zone_deferred_delta")
            ).scalar_one()
            == 0
        )


def test_absent_delegation_is_removed_but_old_event_cannot_reactivate_it(
    repository: Repository,
) -> None:
    delta(
        repository,
        "old",
        {"a.gov": "ADDED", "gone.gov": "ADDED"},
        STAMP - timedelta(days=1),
    )
    receiver = SnapshotReceiver(repository)
    receiver.accept(snapshot(["a.gov"])[0])
    drain(receiver)
    delta(repository, "late-old", {"gone.gov": "ADDED"}, STAMP - timedelta(hours=1))
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT active FROM domain_delegation WHERE domain_name='gone.gov'"
                )
            ).scalar_one()
            is False
        )
        assert (
            connection.execute(text("SELECT count(*) FROM inbox_event")).scalar_one()
            == 2
        )


def test_changed_manifest_time_is_rejected(repository: Repository) -> None:
    receiver = SnapshotReceiver(repository)
    first, second = snapshot(["a.gov", "b.gov"])
    receiver.accept(first)
    changed = json.loads(second)
    changed["data"]["revision_recorded_at"] = (STAMP + timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="MANIFEST_CONFLICT"):
        receiver.accept(json.dumps(changed).encode())


def test_two_replayed_inputs_have_no_fabricated_native_coordinate_collision(
    repository: Repository,
) -> None:
    coordinate = KafkaCoordinate(EXPECTED_TOPIC, -1, -1)
    for index in range(2):
        raw = _batch(index, "ADDED", final=index == 1)
        assert repository.accept(parse_delta_batch(raw, coordinate), coordinate)
    with repository._engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM inbox_event")).scalar_one()
            == 2
        )


def test_held_snapshot_blocks_only_its_zone(repository: Repository) -> None:
    delta(repository, "old-gov", {"a.gov": "ADDED"}, STAMP - timedelta(days=1))
    coordinate = KafkaCoordinate(EXPECTED_TOPIC, 0, 1234)
    raw = _batch(0, "ADDED", final=True)
    repository.accept(parse_delta_batch(raw, coordinate), coordinate)
    SnapshotReceiver(repository).accept(snapshot(["a.gov", "b.gov"])[0])
    lease = repository.claim_frontier(worker_id="test", lease_seconds=120)
    assert lease is not None and lease.domain_name == "example.com"


def test_zone_scope_claims_only_existing_authoritative_scope(
    repository: Repository,
) -> None:
    delta(repository, "gov", {"a.gov": "ADDED"}, STAMP)
    repository.triage_zone_scope = "gov"
    lease = repository.claim_frontier(worker_id="test", lease_seconds=120)
    assert lease is not None and lease.domain_name == "a.gov"


def test_parallel_pool_has_a_barrier_and_transaction_per_slot(
    repository: Repository,
) -> None:
    parallel = Repository(
        repository._engine.url.render_as_string(hide_password=False),
        concurrent_workers=4,
    )
    from contextlib import ExitStack

    from sqlalchemy.pool import QueuePool

    try:
        with ExitStack() as connections:
            # Four session barriers, four work transactions, one sampler.
            for _ in range(9):
                connection = connections.enter_context(parallel._engine.connect())
                assert connection.execute(text("SELECT 1")).scalar_one() == 1
        assert isinstance(parallel._engine.pool, QueuePool)
        assert parallel._engine.pool.checkedout() == 0
        assert parallel._engine.pool.checkedin() == 4
    finally:
        parallel.close()


def test_native_delta_and_snapshot_apply_share_zone_transaction_fence(
    repository: Repository,
) -> None:
    receiver = SnapshotReceiver(repository)
    receiver.accept(snapshot(["a.gov"])[0])
    assert receiver.work_once()  # Verify before attempting application.
    with ThreadPoolExecutor(max_workers=2) as executor:
        with repository._engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('gov',3))")
            )
            native = executor.submit(
                delta,
                repository,
                "concurrent-removal",
                {"a.gov": "REMOVED"},
                STAMP + timedelta(days=1),
            )
            application = executor.submit(receiver.work_once)
            # Both transactions must wait for the same per-zone fence.
            from time import monotonic, sleep

            deadline = monotonic() + 5
            blocked = 0
            while monotonic() < deadline:
                blocked = int(
                    connection.execute(
                        text(
                            "SELECT count(*) FROM pg_locks WHERE locktype='advisory' "
                            "AND NOT granted AND database=(SELECT oid FROM "
                            "pg_database WHERE datname=current_database())"
                        )
                    ).scalar_one()
                )
                if blocked >= 2:
                    break
                sleep(0.01)
            assert blocked >= 2
            assert not native.done() and not application.done()
        native.result(timeout=5)
        assert application.result(timeout=5)
    drain(receiver)
    with repository._engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT active FROM domain_delegation WHERE domain_name='a.gov'")
            ).scalar_one()
            is False
        )
