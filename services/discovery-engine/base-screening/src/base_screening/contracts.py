from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import cast

from aelev_contracts.validation import ContractValidationError, validate_event

EXPECTED_TOPIC = "discovery.domain-delegation-deltas.v1"
EXPECTED_TYPE = "com.aelev.domain-delegation-delta-batch.v1"


@dataclass(frozen=True, slots=True)
class KafkaCoordinate:
    topic: str
    partition: int
    offset: int


@dataclass(frozen=True, slots=True)
class DeltaChange:
    domain_name: str
    operation: str
    nameservers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeltaBatch:
    inbox_id: str
    event_id: str
    event_source: str
    event_digest: str
    delta_batch_id: str
    zone_name: str
    revision_id: str
    revision_digest: str
    previous_revision_id: str | None
    previous_revision_digest: str | None
    batch_index: int
    is_last_batch: bool
    changes: tuple[DeltaChange, ...]
    raw: bytes
    traceparent: str | None = None


def parse_delta_batch(raw: bytes, coordinate: KafkaCoordinate) -> DeltaBatch:
    if coordinate.topic != EXPECTED_TOPIC:
        raise ValueError("UNEXPECTED_KAFKA_TOPIC")
    try:
        value = cast(object, json.loads(raw))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("INVALID_EVENT_JSON") from error
    if not isinstance(value, dict):
        raise ValueError("INVALID_CLOUD_EVENT")
    event = cast(dict[str, object], value)
    if event.get("type") != EXPECTED_TYPE:
        raise ValueError("UNEXPECTED_EVENT_TYPE")
    try:
        validate_event("DomainDelegationDeltaBatch", event)
    except ContractValidationError as error:
        raise ValueError("CONTRACT_VALIDATION_FAILED") from error
    data = cast(dict[str, object], event["data"])
    provenance = cast(dict[str, object], data["provenance"])
    if provenance["owner_context"] != "ZONE_INGESTION":
        raise ValueError("UNAUTHORIZED_EVENT_OWNER")
    changes = tuple(
        DeltaChange(
            domain_name=cast(str, item["domain_name"]).lower().rstrip("."),
            operation=cast(str, item["operation"]),
            nameservers=tuple(cast(list[str], item["nameservers"])),
        )
        for item in cast(list[dict[str, object]], data["changes"])
    )
    return DeltaBatch(
        inbox_id="sha256:"
        + hashlib.sha256(f"{event['source']}\x1f{event['id']}".encode()).hexdigest(),
        event_id=cast(str, event["id"]),
        event_source=cast(str, event["source"]),
        event_digest="sha256:" + hashlib.sha256(raw).hexdigest(),
        delta_batch_id=cast(str, data["delta_batch_id"]),
        zone_name=cast(str, data["zone_name"]).lower().rstrip("."),
        revision_id=cast(str, data["revision_id"]),
        revision_digest=cast(str, data["revision_digest"]),
        previous_revision_id=cast(str | None, data.get("previous_revision_id")),
        previous_revision_digest=cast(str | None, data.get("previous_revision_digest")),
        batch_index=cast(int, data["batch_index"]),
        is_last_batch=cast(bool, data["is_last_batch"]),
        changes=changes,
        raw=raw,
        traceparent=cast(str, event["traceparent"]),
    )
