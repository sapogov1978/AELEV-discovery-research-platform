"""Use the pinned public contracts, preserving immutable material and event IDs."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from aelev_contracts.validation import validate_event

from .json_codec import encode as encode

COMMAND_TOPIC = "discovery.stage-commands.v1"
LIFECYCLE_TOPIC = "discovery.domain-delegation-lifecycle.v1"
COMPRESSED_SCHEMA = "https://schemas.aelev.dev/discovery-compressed-json/v1"
MAX_VALUE = 8_388_608


def digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def object_value(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("ASC_OBJECT_REQUIRED")
    return cast(dict[str, Any], value)


def unwrap(value: object) -> dict[str, Any]:
    wrapped = object_value(value)
    material = object_value(wrapped.get("value"))
    if digest(encode(material)) != wrapped.get("digest"):
        raise ValueError("ASC_MATERIAL_DIGEST_MISMATCH")
    if wrapped.get("schema_ref") != COMPRESSED_SCHEMA:
        return material
    if material.get("encoding") != "GZIP_BASE64":
        raise ValueError("ASC_MATERIAL_ENCODING_INVALID")
    encoded = material.get("payload")
    if not isinstance(encoded, str) or len(encoded) > MAX_VALUE * 2:
        raise ValueError("ASC_MATERIAL_SIZE_LIMIT")
    try:
        with gzip.GzipFile(
            fileobj=io.BytesIO(base64.b64decode(encoded, validate=True))
        ) as stream:
            raw = stream.read(MAX_VALUE + 1)
    except (OSError, EOFError, ValueError) as error:
        raise ValueError("ASC_MATERIAL_ENCODING_INVALID") from error
    if len(raw) > MAX_VALUE or digest(raw) != material.get("data_digest"):
        raise ValueError("ASC_MATERIAL_DIGEST_OR_SIZE_INVALID")
    return object_value(json.loads(raw))


def structured(value: dict[str, Any], schema: str) -> dict[str, Any]:
    return {"schema_ref": schema, "digest": digest(encode(value)), "value": value}


def event(name: str, data: dict[str, Any], *, identity: str, causation: str) -> bytes:
    identifier = str(
        uuid.uuid5(uuid.NAMESPACE_URL, "urn:aelev:advance-screening:" + identity)
    )
    timestamp = datetime.now(UTC).isoformat()
    trace = hashlib.sha256(identifier.encode()).hexdigest()
    kind, version = {
        "DiscoveryStageCommand": ("discovery-stage-command", "1"),
        "ConnectorBuildRequestedV4": ("connector-build-requested", "4"),
        "ConnectorBuildRequestRevoked": ("connector-build-request-revoked", "1"),
        "AdvanceScreeningSiteAccepted": ("advance-screening-site-accepted", "1"),
        "AdvanceScreeningSiteAcceptanceRevoked": (
            "advance-screening-site-acceptance-revoked",
            "1",
        ),
    }[name]
    envelope: dict[str, Any] = {
        "specversion": "1.0",
        "id": identifier,
        "source": "urn:aelev:advance-screening",
        "type": f"com.aelev.{kind}.v{version}",
        "time": timestamp,
        "subject": str(
            data.get(
                "site_id", data.get("frontier_id", data.get("source_candidate_id"))
            )
        ),
        "datacontenttype": "application/json",
        "dataschema": f"https://schemas.aelev.dev/events/v1#/$defs/{name}",
        "correlationid": str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
        "causationid": str(uuid.uuid5(uuid.NAMESPACE_URL, causation)),
        "traceparent": f"00-{trace[:32]}-{trace[32:48]}-01",
        "data": {
            "schema_version": f"{version}.0.0",
            "recorded_at": timestamp,
            "provenance": {
                "owner_context": (
                    "ADVANCE_SCREENING"
                    if name.startswith("AdvanceScreeningSite")
                    else "WEB_DISCOVERY_CRAWLER"
                ),
                "producer_id": "advance-screening",
                "producer_version": "0.1.0",
                "input_refs": [{"id": causation, "version": "1"}],
            },
            **data,
        },
    }
    validate_event(name, envelope)
    raw = encode(envelope)
    if len(raw) > 950_000:
        raise ValueError("ASC_EVENT_SIZE_LIMIT")
    return raw


def parse(name: str, raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_VALUE:
        raise ValueError("ASC_EVENT_SIZE_LIMIT")
    value = object_value(json.loads(raw))
    validate_event(name, value)
    return value
