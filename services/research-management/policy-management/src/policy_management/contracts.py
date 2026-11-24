"""Validation and construction of exported Kafka contracts."""

# pyright: reportUnknownMemberType=false

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator

POLICY_PUBLISHED_TOPIC = "policy.published.v4"
LOCALIZATION_REQUEST_TOPIC = "policy.localization-requests.v4"
LOCALIZATION_RESULT_TOPIC = "policy.localization-results.v4"
LEGACY_POLICY_PUBLISHED_TOPIC = "policy.published.v3"
LEGACY_LOCALIZATION_REQUEST_TOPIC = "policy.localization-requests.v3"
LEGACY_LOCALIZATION_RESULT_TOPIC = "policy.localization-results.v3"
OWNED_TOPICS = (
    POLICY_PUBLISHED_TOPIC,
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_RESULT_TOPIC,
    LEGACY_POLICY_PUBLISHED_TOPIC,
    LEGACY_LOCALIZATION_REQUEST_TOPIC,
    LEGACY_LOCALIZATION_RESULT_TOPIC,
)
TRANSLATION_PRIORITY_TOPIC = "translation.requests.priority.v2"
TRANSLATION_RESULT_TOPIC = "translation.results.v2"
LEGACY_TRANSLATION_RESULT_TOPIC = "translation.results.v1"


@lru_cache(maxsize=1)
def _schemas() -> dict[str, Mapping[str, Any] | bool]:
    root = Path(
        os.environ.get(
            "AELEV_PMS_CONTRACT_ROOT",
            Path(__file__).resolve().parents[2] / "contracts",
        )
    )
    artifact = json.loads(
        (root / "policy-management-v4.json").read_text(encoding="utf-8")
    )
    return cast(dict[str, Mapping[str, Any] | bool], artifact["schemas"])


def validate_event(name: str, event: object) -> None:
    """Validate an event against the exported canonical schema."""
    Draft202012Validator(_schemas()[name]).validate(event)


def event(
    name: str,
    *,
    event_id: str,
    subject: str,
    data: dict[str, object],
    correlation_id: str,
    causation_id: str,
    producer: str = "policy-management",
    owner_context: str = "POLICY_MANAGEMENT",
) -> tuple[bytes, str]:
    """Create validated canonical CloudEvents bytes and their digest."""
    timestamp = str(data.get("recorded_at") or datetime.now(UTC).isoformat())
    major = (
        4
        if name.endswith("V4")
        else 3
        if name.endswith("V3")
        else 2
        if name.endswith("V2")
        else 1
    )
    base_name = name[:-2] if major in {2, 3, 4} else name
    type_name = "".join(
        ("-" + character.lower()) if character.isupper() else character
        for character in base_name
    ).lstrip("-")
    envelope: dict[str, object] = {
        "specversion": "1.0",
        "id": event_id,
        "source": "urn:aelev:policy-management",
        "type": f"com.aelev.{type_name}.v{major}",
        "time": timestamp,
        "subject": subject,
        "datacontenttype": "application/json",
        "dataschema": f"https://schemas.aelev.dev/events/v1#/$defs/{name}",
        "correlationid": correlation_id,
        "causationid": causation_id,
        "traceparent": "00-"
        + hashlib.sha256(correlation_id.encode()).hexdigest()[:32]
        + "-0000000000000001-01",
        "data": {
            "schema_version": f"{major}.0.0",
            "recorded_at": timestamp,
            "provenance": {
                "owner_context": owner_context,
                "producer_id": producer,
                "producer_version": "0.1.0",
                "input_refs": [],
            },
            **data,
        },
    }
    validate_event(name, envelope)
    raw = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return raw, "sha256:" + hashlib.sha256(raw).hexdigest()


def deterministic_id(namespace: str, *values: object) -> str:
    """Return a stable UUID for one logical intent."""
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, namespace + ":" + ":".join(map(str, values)))
    )
