"""Compatible Kafka contracts for independently deployed discovery stages."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import uuid
from datetime import UTC, datetime

from aelev_contracts.validation import validate_event

COMMAND_TOPIC = "discovery.stage-commands.v1"
COMPRESSED_SCHEMA = "https://schemas.aelev.dev/discovery-compressed-json/v1"


def cascade_event_id(producer: str, identity: str) -> str:
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"urn:aelev:cascade:{producer}:{identity}")
    )


def digest(value: object) -> str:
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
    )


def structured(value: dict[str, object], schema: str) -> dict[str, object]:
    return {"schema_ref": schema, "digest": digest(value), "value": value}


def compressed_structured(value: dict[str, object]) -> dict[str, object]:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    if len(raw) > 8_388_608:
        raise ValueError("STAGE_VALUE_DECOMPRESSION_LIMIT")
    return structured(
        {
            "encoding": "GZIP_BASE64",
            "data_digest": digest(value),
            "payload": base64.b64encode(gzip.compress(raw, mtime=0)).decode(),
        },
        COMPRESSED_SCHEMA,
    )


def event_bytes(
    name: str, data: dict[str, object], *, producer: str, identity: str, causation: str
) -> bytes:
    timestamp = datetime.now(UTC).isoformat()
    event_id = cascade_event_id(producer, identity)
    trace = hashlib.sha256(event_id.encode()).hexdigest()
    if name != "DiscoveryStageCommand":
        raise ValueError("BASE_SCREENING_ONLY_EMITS_STAGE_COMMANDS")
    event: dict[str, object] = {
        "specversion": "1.0",
        "id": event_id,
        "source": f"urn:aelev:{producer}",
        "type": "com.aelev.discovery-stage-command.v1",
        "time": timestamp,
        "subject": str(data["frontier_id"]),
        "datacontenttype": "application/json",
        "dataschema": f"https://schemas.aelev.dev/events/v1#/$defs/{name}",
        "correlationid": str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                "urn:aelev:cascade-correlation:" + str(data["job_id"]),
            )
        ),
        "causationid": str(
            uuid.uuid5(uuid.NAMESPACE_URL, "urn:aelev:cascade-causation:" + causation)
        ),
        "traceparent": f"00-{trace[:32]}-{trace[32:48]}-01",
        "data": {
            "schema_version": "1.0.0",
            "recorded_at": timestamp,
            "provenance": {
                "owner_context": "WEB_DISCOVERY_CRAWLER",
                "producer_id": producer,
                "producer_version": "0.1.0",
                "input_refs": [{"id": causation, "version": "1"}],
            },
            **data,
        },
    }
    validate_event(name, event)
    raw = json.dumps(
        event, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    if len(raw) > 950_000:
        raise ValueError("CASCADE_EVENT_TOO_LARGE")
    return raw
