from __future__ import annotations

import json
from pathlib import Path

import pytest

from base_screening.contracts import KafkaCoordinate, parse_delta_batch

CONTRACT_ROOT = Path(__file__).resolve().parents[1] / "contracts"


def _event() -> bytes:
    event = json.loads(
        (CONTRACT_ROOT / "examples/DomainDelegationDeltaBatch.json").read_text(
            encoding="utf-8"
        )
    )
    event["data"]["delta_batch_id"] = "delta:com:revision-one:0"
    event["data"]["zone_name"] = "COM"
    event["data"]["revision_id"] = "revision-one"
    event["data"]["changes"] = [
        {
            "domain_name": "EXAMPLE.COM.",
            "operation": "ADDED",
            "previous_nameservers": [],
            "nameservers": ["A.IANA-SERVERS.NET"],
        }
    ]
    return json.dumps(event, separators=(",", ":")).encode()


def test_parse_zone_ingestion_delta() -> None:
    parsed = parse_delta_batch(
        _event(),
        KafkaCoordinate("discovery.domain-delegation-deltas.v1", 2, 10),
    )
    assert parsed.zone_name == "com"
    assert parsed.changes[0].domain_name == "example.com"
    assert parsed.changes[0].operation == "ADDED"
    assert parsed.previous_revision_id == "example"
    assert parsed.previous_revision_digest == "sha256:" + "0" * 64
    assert parsed.traceparent == (
        "00-00000000000000000000000000000001-0000000000000001-01"
    )


def test_reject_other_topic() -> None:
    with pytest.raises(ValueError, match="UNEXPECTED_KAFKA_TOPIC"):
        parse_delta_batch(_event(), KafkaCoordinate("other", 0, 0))
