"""Kafka envelopes owned by Discovery Scope."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

from .domain import digest, encode

MODE_TOPIC = "discovery.scope-mode.v2"
ADMITTED_TOPIC = "discovery.user-research-target-admissions.v2"
REVOKED_TOPIC = "discovery.user-research-target-revocations.v2"
MODE_TYPE = "com.aelev.discovery-scope-mode-changed.v2"
ADMITTED_TYPE = "com.aelev.user-research-target-admitted.v2"
REVOKED_TYPE = "com.aelev.user-research-target-revoked.v2"


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def cloud_event(event_type: str, subject: str, data: dict[str, object]) -> bytes:
    payload_digest = digest(encode(data))
    event_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"urn:aelev:discovery-scope:{event_type}:{subject}:{payload_digest}",
        )
    )
    return encode(
        {
            "specversion": "1.0",
            "id": event_id,
            "source": "urn:aelev:discovery-scope",
            "type": event_type,
            "time": data["recorded_at"],
            "subject": subject,
            "datacontenttype": "application/json",
            "dataschema": "https://schemas.aelev.dev/events/v1",
            "correlationid": str(
                uuid.uuid5(uuid.NAMESPACE_URL, f"discovery-scope:{subject}")
            ),
            "causationid": str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"discovery-scope:{event_type}:{subject}:cause",
                )
            ),
            "traceparent": "00-"
            + hashlib.sha256(f"{event_type}:{subject}".encode()).hexdigest()[:32]
            + "-"
            + hashlib.sha256(payload_digest.encode()).hexdigest()[:16]
            + "-01",
            "data": data,
        }
    )


def base_data(_owner_value: dict[str, object]) -> dict[str, object]:
    return {
        "recorded_at": now(),
        "schema_version": "2.0.0",
        "provenance": {
            "owner_context": "DISCOVERY_SCOPE",
            "producer_id": "discovery-scope",
            "producer_version": "2.0.0",
            "input_refs": [],
        },
    }


def event_id(payload: bytes) -> str:
    value = json.loads(payload)
    result = value.get("id")
    if not isinstance(result, str):
        raise ValueError("DSC_EVENT_ID_INVALID")
    return result
