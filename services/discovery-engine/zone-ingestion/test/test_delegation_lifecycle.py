from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.engine import make_url

from zone_ingestion.domain import DelegationDelta
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.schema import (
    delegation_tombstone,
    metadata,
    outbox_event,
    zone_catalog,
    zone_revision,
)


def _revision_id(name: str) -> str:
    return "zone-revision:" + str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def test_remove_and_reintroduce_publish_monotonic_lifecycle_generation() -> None:
    database_url = os.getenv("AELEV_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("isolated PostgreSQL is required")
    parsed = make_url(database_url)
    if parsed.host != "127.0.0.1" or parsed.database != "zone_performance_test":
        pytest.skip("refusing a non-isolated store")
    engine = create_engine(database_url)
    metadata.drop_all(engine)
    metadata.create_all(engine)
    removed_revision_id = _revision_id("lifecycle-removed")
    active_revision_id = _revision_id("lifecycle-active")
    previous_revision_id = _revision_id("lifecycle-previous")
    stamp = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(zone_catalog).values(
                zone_name="gov",
                delegated=True,
                enabled=True,
                iana_revision="2026101300",
                catalog_refreshed_at=stamp,
            )
        )
        connection.execute(
            insert(zone_revision),
            [
                {
                    "revision_id": previous_revision_id,
                    "zone_name": "gov",
                    "provider_revision": "previous",
                    "previous_revision_id": None,
                    "state": "PUBLISHED",
                    "normalized_digest": "sha256:" + "1" * 64,
                    "committed_at": stamp,
                    "published_at": stamp,
                },
                {
                    "revision_id": removed_revision_id,
                    "zone_name": "gov",
                    "provider_revision": "removed",
                    "previous_revision_id": previous_revision_id,
                    "state": "COMMITTED",
                    "normalized_digest": "sha256:" + "2" * 64,
                    "committed_at": stamp,
                    "published_at": None,
                },
                {
                    "revision_id": active_revision_id,
                    "zone_name": "gov",
                    "provider_revision": "active",
                    "previous_revision_id": removed_revision_id,
                    "state": "COMMITTED",
                    "normalized_digest": "sha256:" + "3" * 64,
                    "committed_at": stamp,
                    "published_at": None,
                },
            ],
        )
    repository = ZoneRepository(engine)
    previous = repository.revision(previous_revision_id)
    removed = repository.revision(removed_revision_id)
    repository.append_delta_batch(
        revision=removed,
        previous=previous,
        batch_index=0,
        is_last_batch=True,
        changes=(
            DelegationDelta(
                "example.gov",
                "REMOVED",
                ("ns1.example.net",),
                (),
            ),
        ),
    )
    active = repository.revision(active_revision_id)
    repository.append_delta_batch(
        revision=active,
        previous=repository.revision(removed_revision_id),
        batch_index=0,
        is_last_batch=True,
        changes=(
            DelegationDelta(
                "example.gov",
                "REINTRODUCED",
                (),
                ("ns2.example.net",),
            ),
        ),
    )
    with engine.connect() as connection:
        events = [
            row["payload"]
            for row in connection.execute(
                select(outbox_event)
                .where(
                    outbox_event.c.topic == "discovery.domain-delegation-lifecycle.v1"
                )
                .order_by(outbox_event.c.created_at, outbox_event.c.event_id)
            ).mappings()
        ]
        tombstone = connection.execute(select(delegation_tombstone)).mappings().one()
    assert {
        (event["data"]["operation"], event["data"]["delegation_generation"])
        for event in events
    } == {("REMOVED", 1), ("REINTRODUCED", 2)}
    assert tombstone["generation"] == 2
    assert tombstone["reintroduced_revision_id"] == active_revision_id
    engine.dispose()
