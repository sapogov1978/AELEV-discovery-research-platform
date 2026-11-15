"""The installed owner bundle must support every durable-delivery wire frame."""

from __future__ import annotations

import base64
import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from aelev_delivery.journal import ZERO, DeliveryJournal, event_bytes, sha
from sqlalchemy import Engine

ROOT = Path(__file__).resolve().parents[1] / "contracts"
STAMP = datetime(2026, 10, 5, tzinfo=UTC)
FRAMES = {
    "DiscoveryDeliveryRecorded",
    "DiscoveryDeliveryAcknowledged",
    "DiscoveryDeliveryReplayRequested",
    "DomainDelegationSnapshot",
}


def test_runtime_frames_are_required_and_present_in_owner_artifact() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    asyncapi = json.loads((ROOT / "asyncapi.json").read_text())
    definitions = json.loads((ROOT / "schemas/events.schema.json").read_text())
    assert FRAMES <= set(manifest["required_events"]) <= set(manifest["events"])
    assert set(asyncapi["components"]["messages"]) >= FRAMES
    assert set(definitions["$defs"]) >= FRAMES
    assert {"advance-screening", "candidate-screening"} <= set(
        definitions["$defs"]["DiscoveryDeliveryRecorded"]["properties"]["recipient"][
            "enum"
        ]
    )


@pytest.fixture
def recorded() -> dict[str, Any]:
    raw = (ROOT / "examples/DomainDelegationDeltaBatch.json").read_bytes()
    original = json.loads(raw)
    sender, recipient = "zone-ingestion", "base-screening"
    topic, key = "discovery.domain-delegation-deltas.v1", "contract-fixture.test"
    stream = sha(
        json.dumps([sender, recipient, topic, key], separators=(",", ":")).encode()
    )
    payload_digest = sha(raw)
    chain = sha(
        json.dumps([stream, 1, ZERO, payload_digest], separators=(",", ":")).encode()
    )
    row = {
        "delivery_id": "contract-delivery",
        "payload": gzip.compress(raw, mtime=0),
        "payload_digest": payload_digest,
        "stream_id": stream,
        "recipient": recipient,
        "topic": topic,
        "partition_key": key,
        "event_source": original["source"],
        "event_id": original["id"],
        "sequence": 1,
        "previous_digest": ZERO,
        "chain_digest": chain,
        "created_at": STAMP,
    }
    engine = Mock(spec=Engine)
    packet = DeliveryJournal(cast(Engine, engine), sender).packet(row)
    assert engine.mock_calls == []
    result = json.loads(packet)
    assert gzip.decompress(base64.b64decode(result["data"]["payload"])) == raw
    assert result["data"]["recipient"] == recipient
    assert result["data"]["payload_digest"] == payload_digest
    return cast(dict[str, Any], result["data"])


def test_recorded_frame_preserves_original_bytes_and_wire_recipient(
    recorded: dict[str, Any],
) -> None:
    assert recorded["encoding"] == "GZIP_BASE64"
    assert recorded["recorded_at"] == STAMP.isoformat()


def test_ack_frame_uses_the_preserved_wire_identity(recorded: dict[str, Any]) -> None:
    data = {
        key: recorded[key]
        for key in (
            "delivery_id",
            "sender",
            "recipient",
            "stream_id",
            "sequence",
            "payload_digest",
            "chain_digest",
        )
    }
    data["committed_at"] = STAMP.isoformat()
    result = json.loads(
        event_bytes(
            "DiscoveryDeliveryAcknowledged", data, str(data["recipient"]), stamp=STAMP
        )
    )
    assert result["source"] == "urn:aelev:" + str(data["recipient"])
    assert result["data"]["committed_at"] == STAMP.isoformat()


def test_replay_request_frame_retains_stream_scope(recorded: dict[str, Any]) -> None:
    data = {
        "request_id": "contract-replay",
        "sender": recorded["sender"],
        "recipient": recorded["recipient"],
        "stream_id": recorded["stream_id"],
        "from_sequence": 1,
        "through_sequence": 1,
    }
    result = json.loads(
        event_bytes(
            "DiscoveryDeliveryReplayRequested",
            data,
            str(data["recipient"]),
            stamp=STAMP,
        )
    )
    assert result["data"]["stream_id"] == recorded["stream_id"]
    assert result["data"]["from_sequence"] == result["data"]["through_sequence"] == 1
