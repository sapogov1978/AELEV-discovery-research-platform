"""Canonical service identities and retained Advance rename compatibility."""

import gzip
import json
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import Mock

from aelev_delivery.journal import (
    ZERO,
    DeliveryJournal,
    compatible_owner_ids,
    identity,
    recipients,
    sha,
)
from sqlalchemy import Engine


def test_new_screening_commands_route_to_advance_screening() -> None:
    raw = json.dumps({"data": {"stage": "SCREENING"}}).encode()

    assert recipients("base-screening", "discovery.stage-commands.v1", raw) == (
        "advance-screening",
    )
    assert compatible_owner_ids("advance-screening") == (
        "advance-screening",
        "candidate-screening",
    )


def test_legacy_archive_replay_preserves_original_wire_sender() -> None:
    event = _delivery_packet("candidate-screening")

    assert event["source"] == "urn:aelev:candidate-screening"
    assert event["data"]["sender"] == "candidate-screening"


def test_new_archive_uses_advance_screening_wire_sender() -> None:
    event = _delivery_packet("advance-screening")

    assert event["source"] == "urn:aelev:advance-screening"
    assert event["data"]["sender"] == "advance-screening"


def test_deep_screening_routes_only_its_canonical_identity() -> None:
    raw = json.dumps({"data": {"stage": "RESEARCH", "outcome": "COMPLETED"}}).encode()

    assert recipients("deep-screening", "discovery.stage-results.v1", raw) == (
        "base-screening",
        "connector-builder",
    )
    assert compatible_owner_ids("deep-screening") == ("deep-screening",)


def _delivery_packet(wire_owner: str) -> dict[str, Any]:
    event_id = "screening-result"
    event_source = f"urn:aelev:{wire_owner}"
    original = json.dumps(
        {"id": event_id, "source": event_source},
        separators=(",", ":"),
    ).encode()
    topic = "discovery.stage-results.v1"
    key = "frontier-1"
    recipient = "base-screening"
    stream_id = sha(
        json.dumps([wire_owner, recipient, topic, key], separators=(",", ":")).encode()
    )
    payload_digest = sha(original)
    chain_digest = sha(
        json.dumps([stream_id, 1, ZERO, payload_digest], separators=(",", ":")).encode()
    )
    packet = DeliveryJournal(cast(Engine, Mock()), "advance-screening").packet(
        {
            "delivery_id": identity(f"{stream_id}:{event_source}:{event_id}"),
            "recipient": recipient,
            "stream_id": stream_id,
            "sequence": 1,
            "topic": topic,
            "partition_key": key,
            "event_source": event_source,
            "event_id": event_id,
            "payload_digest": payload_digest,
            "previous_digest": ZERO,
            "chain_digest": chain_digest,
            "payload": gzip.compress(original, mtime=0),
            "created_at": datetime(2026, 10, 16, tzinfo=UTC),
        }
    )
    return json.loads(packet)
