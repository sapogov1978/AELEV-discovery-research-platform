from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, insert, select, update

from zone_ingestion.artifacts import LocalArtifactStore
from zone_ingestion.catalog import (
    CzdsAvailableZone,
    CzdsClient,
    CzdsGrantStatus,
    TldEntry,
    TldSnapshot,
)
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.schema import (
    metadata,
    outbox_event,
    zone_access_grant,
    zone_catalog,
    zone_revision,
)
from zone_ingestion.service import ZoneIngestionService


def _status(*, state: str = "Approved") -> CzdsGrantStatus:
    return CzdsGrantStatus(
        request_id="request-aaa",
        zone_name="aaa",
        status=state,
        created_at=datetime(2026, 9, 7, 10, 41, 11, tzinfo=UTC),
        updated_at=datetime(2026, 9, 11, 18, 48, 27, tzinfo=UTC),
        expires_at=datetime(2027, 9, 11, 23, 59, 59, tzinfo=UTC),
        auto_renew=True,
    )


def test_reconcile_czds_grant_creates_and_deactivates_provider_record() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026091300",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("aaa"),),
        )
    )

    assert repository.reconcile_czds_grants([_status()]) == 1
    with engine.connect() as connection:
        grant = connection.execute(select(zone_access_grant)).mappings().one()
    assert grant["state"] == "ACTIVE"
    assert grant["provider_request_id"] == "request-aaa"
    assert grant["provider_status"] == "Approved"
    assert grant["provider_auto_renew"] is True

    assert repository.reconcile_czds_grants([_status(state="Revoked")]) == 1
    with engine.connect() as connection:
        grant = connection.execute(select(zone_access_grant)).mappings().one()
    assert grant["state"] == "INACTIVE"
    assert grant["provider_status"] == "Revoked"


def test_new_catalogue_zones_are_disabled_and_operator_choice_is_preserved() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101300",
            digest="sha256:" + "1" * 64,
            entries=(TldEntry("gov"), TldEntry("com")),
        )
    )

    assert repository.zone("gov")["enabled"] is False
    assert repository.zone("com")["enabled"] is False

    repository.set_zone_enabled("gov", True)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101400",
            digest="sha256:" + "2" * 64,
            entries=(TldEntry("gov"), TldEntry("com"), TldEntry("net")),
        )
    )

    assert repository.zone("gov")["enabled"] is True
    assert repository.zone("com")["enabled"] is False
    assert repository.zone("net")["enabled"] is False


def test_automatic_discovery_respects_operator_disabled_zones(tmp_path: Path) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026091300",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("aaa"), TldEntry("research")),
        )
    )
    statuses = (
        _status(),
        replace(_status(), zone_name="research", request_id="research"),
    )
    catalogue = tuple(
        CzdsAvailableZone(
            zone, f"https://czds-download-api.icann.org/czds/downloads/{zone}.zone"
        )
        for zone in ("aaa", "research")
    )
    repository.set_zone_enabled("aaa", True)
    repository.set_zone_enabled("research", True)
    with engine.begin() as connection:
        connection.execute(
            update(zone_catalog)
            .where(zone_catalog.c.zone_name == "research")
            .values(enabled=False)
        )
    service = ZoneIngestionService(
        repository,
        LocalArtifactStore(tmp_path / "artifacts"),
        work_root=tmp_path / "work",
    )
    client = CzdsClient(username="not-used", password="not-used")
    with (
        patch.object(CzdsClient, "catalogue", return_value=catalogue),
        patch.object(CzdsClient, "grant_statuses", return_value=statuses),
        patch.object(CzdsClient, "resolve_links", return_value=()) as resolve,
    ):
        assert service.discover_czds_revisions(client) == ()
        resolve.assert_called_once_with(catalogue, {"aaa"})
    assert repository.zone("research")["enabled"] is False
    assert repository.zone("research")["czds_availability"]["available"] is True


def test_zone_keeps_current_published_revision_when_latest_attempt_failed() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026091300",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("aaa"),),
        )
    )
    with engine.begin() as connection:
        connection.execute(
            insert(zone_revision),
            [
                {
                    "revision_id": "published-revision",
                    "zone_name": "aaa",
                    "provider_revision": "provider-1",
                    "state": "PUBLISHED",
                    "delegation_count": 42,
                    "started_at": datetime(2026, 9, 12, tzinfo=UTC),
                    "updated_at": datetime(2026, 9, 12, tzinfo=UTC),
                },
                {
                    "revision_id": "failed-revision",
                    "zone_name": "aaa",
                    "provider_revision": "provider-2",
                    "state": "FAILED",
                    "delegation_count": None,
                    "started_at": datetime(2026, 9, 13, tzinfo=UTC),
                    "updated_at": datetime(2026, 9, 13, tzinfo=UTC),
                },
            ],
        )

    zone = repository.zone("aaa")

    assert zone["latest_revision"]["revision_id"] == "failed-revision"
    assert zone["current_revision"]["revision_id"] == "published-revision"
    assert zone["current_revision"]["delegation_count"] == 42


def test_publication_statistics_count_kafka_acknowledged_records() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101300",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("gov"),),
        )
    )
    now = datetime(2026, 10, 13, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(zone_revision).values(
                revision_id="revision-gov",
                zone_name="gov",
                provider_revision="provider-1",
                state="OUTBOX_READY",
                added_delta_count=3,
                removed_delta_count=1,
                started_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            insert(outbox_event),
            [
                {
                    "event_id": "published-batch",
                    "revision_id": "revision-gov",
                    "aggregate_key": "gov",
                    "topic": "discovery.domain-delegation-deltas.v1",
                    "event_type": "test",
                    "payload": {"data": {"changes": [{}, {}, {}]}},
                    "payload_digest": "sha256:" + "1" * 64,
                    "published_at": now,
                },
                {
                    "event_id": "pending-batch",
                    "revision_id": "revision-gov",
                    "aggregate_key": "gov",
                    "topic": "discovery.domain-delegation-deltas.v1",
                    "event_type": "test",
                    "payload": {"data": {"changes": [{}]}},
                    "payload_digest": "sha256:" + "2" * 64,
                    "published_at": None,
                },
            ],
        )

    statistics = repository.publication_statistics()

    assert statistics["published_records"] == 3
    assert statistics["awaiting_publication_records"] == 1
    assert statistics["published_batches"] == 1
    assert statistics["awaiting_publication_batches"] == 1


def test_publication_statistics_count_domains_not_nameserver_change_events() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101500",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("gov"),),
        )
    )
    first = datetime(2026, 10, 14, tzinfo=UTC)
    current = datetime(2026, 10, 15, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(zone_revision),
            [
                {
                    "revision_id": "revision-gov-initial",
                    "zone_name": "gov",
                    "provider_revision": "provider-1",
                    "state": "PUBLISHED",
                    "delegation_count": 16_888,
                    "added_delta_count": 16_888,
                    "removed_delta_count": 0,
                    "nameservers_changed_delta_count": 0,
                    "reintroduced_delta_count": 0,
                    "started_at": first,
                    "published_at": first,
                    "updated_at": first,
                },
                {
                    "revision_id": "revision-gov-nameservers",
                    "zone_name": "gov",
                    "provider_revision": "provider-2",
                    "state": "PUBLISHED",
                    "delegation_count": 16_888,
                    "added_delta_count": 0,
                    "removed_delta_count": 0,
                    "nameservers_changed_delta_count": 9,
                    "reintroduced_delta_count": 0,
                    "started_at": current,
                    "published_at": current,
                    "updated_at": current,
                },
            ],
        )

    statistics = repository.publication_statistics()

    assert statistics["published_records"] == 16_897
    assert statistics["published_domains"] == 16_888
    assert statistics["published_zones"] == 1
