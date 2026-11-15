"""Mixed owner outboxes must not lose or block either declared Kafka route."""

from __future__ import annotations

import gzip
import json
from collections.abc import Generator
from typing import Any

import pytest
from aelev_delivery.importer import import_outbox
from aelev_delivery.journal import sha
from postgres_fixture import isolated_database
from sqlalchemy import Connection, text
from test_operator_decisions import (
    _seed_screened_page,  # pyright: ignore[reportPrivateUsage]
)
from test_policy_projection import _event  # pyright: ignore[reportPrivateUsage]

from base_screening.delivery_routes import create_journal, recipients
from base_screening.repository import Repository


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


def _localization(major: int) -> bytes:
    event = json.loads(
        _event(
            f"PolicyLocalizationRequestedV{major}",
            f"com.aelev.policy-localization-requested.v{major}",
            {"target_language": "de", "requested_by": "service:base-screening"},
        )
    )
    event["source"] = "urn:aelev:base-screening"
    event["data"]["request_id"] = event["id"]
    event["data"]["provenance"]["producer_id"] = "base-screening"
    return json.dumps(event).encode()


@pytest.mark.parametrize("major", [3, 4])
def test_declared_localization_has_no_discovery_recipient(major: int) -> None:
    assert (
        recipients(
            "base-screening",
            f"policy.localization-requests.v{major}",
            _localization(major),
        )
        == ()
    )


@pytest.mark.parametrize(
    "mutation",
    ["source", "requested_by", "request_id", "producer_id", "schema_version"],
)
def test_invalid_localization_is_never_silently_excluded(mutation: str) -> None:
    event = json.loads(_localization(4))
    if mutation == "source":
        event["source"] = "urn:aelev:policy-management"
    elif mutation == "producer_id":
        event["data"]["provenance"][mutation] = "policy-management"
    else:
        event["data"][mutation] = "invalid"
    with pytest.raises(ValueError):
        recipients(
            "base-screening",
            "policy.localization-requests.v4",
            json.dumps(event).encode(),
        )


def test_mismatched_topic_version_and_unknown_routes_fail_closed() -> None:
    with pytest.raises(ValueError):
        recipients(
            "base-screening", "policy.localization-requests.v4", _localization(3)
        )
    with pytest.raises(ValueError, match="UNDECLARED_DELIVERY_ROUTE"):
        recipients(
            "base-screening", "policy.localization-requests.v5", _localization(4)
        )
    with pytest.raises(ValueError, match="UNDECLARED_DELIVERY_ROUTE"):
        recipients(
            "advance-screening", "policy.localization-requests.v4", _localization(4)
        )


@pytest.mark.parametrize(
    ("owner", "topic", "raw"),
    [
        ("zone-ingestion", "discovery.domain-delegation-deltas.v1", b"{}"),
        (
            "advance-screening",
            "discovery.stage-results.v1",
            b'{"data":{"stage":"SCREENING","outcome":"REJECT"}}',
        ),
    ],
)
def test_incoming_owner_routes_remain_available(
    owner: str, topic: str, raw: bytes
) -> None:
    assert recipients(owner, topic, raw) == ("base-screening",)


def _seed_command(database: Connection) -> None:
    _seed_screened_page(database)
    repository = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        repository.record_operator_decision(
            "page",
            actor_id="operator",
            idempotency_key="accept",
            action="ACCEPT",
            rationale="saved material",
        )
    finally:
        repository.close()


def _insert_localization(
    database: Connection, major: int, *, topic: str | None = None
) -> None:
    raw = _localization(major)
    database.execute(
        text(
            "INSERT INTO outbox_event(event_id,event_type,topic,partition_key,payload,"
            "payload_digest,state) "
            "VALUES (:id,:type,:topic,'policy',:raw,:digest,'PENDING')"
        ),
        {
            "id": json.loads(raw)["id"],
            "type": f"PolicyLocalizationRequestedV{major}",
            "topic": topic or f"policy.localization-requests.v{major}",
            "raw": raw,
            "digest": sha(raw),
        },
    )
    database.commit()


def _source_rows(database: Connection) -> list[dict[str, Any]]:
    rows = (
        database.execute(text("SELECT * FROM outbox_event ORDER BY event_id"))
        .mappings()
        .all()
    )
    database.commit()
    return [dict(row) for row in rows]


def test_mixed_batch_preserves_source_and_imports_only_addressed_commands(
    database: Connection,
) -> None:
    _seed_command(database)
    _insert_localization(database, 3)
    _insert_localization(database, 4)
    before = _source_rows(database)
    journal = create_journal(database.engine)
    assert import_outbox(journal) == 3
    assert import_outbox(journal) == 0
    assert _source_rows(database) == before
    assert (
        database.execute(
            text("SELECT count(*) FROM delivery_import_entry")
        ).scalar_one()
        == 3
    )
    archived = database.execute(text("SELECT * FROM delivery_archive")).mappings().one()
    command = next(
        row for row in before if row["topic"] == "discovery.stage-commands.v1"
    )
    assert gzip.decompress(bytes(archived["payload"])) == bytes(command["payload"])
    assert archived["payload_digest"] == command["payload_digest"]
    assert (
        database.execute(text("SELECT recipient FROM delivery_stream")).scalar_one()
        == "advance-screening"
    )


def test_unknown_route_rolls_back_whole_batch_without_changing_source(
    database: Connection,
) -> None:
    _seed_command(database)
    _insert_localization(database, 3)
    _insert_localization(database, 4, topic="policy.unknown.v1")
    before = _source_rows(database)
    with pytest.raises(ValueError, match="UNDECLARED_DELIVERY_ROUTE"):
        import_outbox(create_journal(database.engine))
    assert _source_rows(database) == before
    for table in (
        "delivery_import_entry",
        "delivery_archive",
        "delivery_stream",
        "delivery_state",
    ):
        assert database.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
