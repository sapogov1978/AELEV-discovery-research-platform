"""Canonical inbound contract for expert-produced temporary zone files."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from aelev_contracts.validation import ContractValidationError, validate_event

TOPIC = "discovery.temporary-zone-files.v1"
EVENT_TYPE = "com.aelev.temporary-zone-file-submitted.v1"
EVENT_NAME = "TemporaryZoneFileSubmitted"
EXPECTED_SOURCE = "urn:aelev:deep-screening"


class TemporaryZoneContractError(ValueError):
    """The inbound event is not a valid temporary zone submission."""


@dataclass(frozen=True, slots=True)
class KafkaCoordinate:
    topic: str
    partition: int
    offset: int


@dataclass(frozen=True, slots=True)
class TemporaryZoneSubmission:
    event_id: str
    event_source: str
    event_digest: str
    temporary_zone_file_id: str
    zone_name: str
    previous_temporary_zone_file_id: str | None
    source_frontier_id: str
    source_page_url: str
    source_snapshot_digest: str
    observed_at: datetime
    content_digest: str
    content_size: int
    uncompressed_size: int
    delegation_count: int
    compressed_content: bytes


def parse_temporary_zone_file(raw: bytes) -> TemporaryZoneSubmission:
    """Validate and decode one canonical CloudEvent without expanding gzip bytes."""
    try:
        event = cast(dict[str, object], json.loads(raw))
        validate_event(EVENT_NAME, event)
        if event.get("source") != EXPECTED_SOURCE:
            raise ValueError("unexpected event source")
        data = cast(dict[str, object], event["data"])
        zone_name = str(data["zone_name"])
        if event.get("subject") != zone_name:
            raise ValueError("event subject does not match zone_name")
        encoded = str(data["content"])
        content = base64.b64decode(encoded, validate=True)
        content_size = int(cast(int, data["content_size"]))
        if len(content) != content_size:
            raise ValueError("compressed content size does not match")
        content_digest = str(data["content_digest"])
        observed_digest = "sha256:" + hashlib.sha256(content).hexdigest()
        if observed_digest != content_digest:
            raise ValueError("compressed content digest does not match")
        observed_at = datetime.fromisoformat(
            str(data["observed_at"]).replace("Z", "+00:00")
        )
        if observed_at.tzinfo is None:
            raise ValueError("observed_at must include a timezone")
        return TemporaryZoneSubmission(
            event_id=str(event["id"]),
            event_source=str(event["source"]),
            event_digest="sha256:" + hashlib.sha256(raw).hexdigest(),
            temporary_zone_file_id=str(data["temporary_zone_file_id"]),
            zone_name=zone_name,
            previous_temporary_zone_file_id=(
                str(data["previous_temporary_zone_file_id"])
                if "previous_temporary_zone_file_id" in data
                else None
            ),
            source_frontier_id=str(data["source_frontier_id"]),
            source_page_url=str(data["source_page_url"]),
            source_snapshot_digest=str(data["source_snapshot_digest"]),
            observed_at=observed_at,
            content_digest=content_digest,
            content_size=content_size,
            uncompressed_size=int(cast(int, data["uncompressed_size"])),
            delegation_count=int(cast(int, data["delegation_count"])),
            compressed_content=content,
        )
    except (
        ContractValidationError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise TemporaryZoneContractError("TEMPORARY_ZONE_CONTRACT_INVALID") from error
