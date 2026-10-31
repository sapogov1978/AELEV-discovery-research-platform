"""Rebuildable read-only projection of accepted Advance Screening sites."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from importlib import import_module
from typing import Any, Protocol, cast

ACCEPTED_TOPIC = "discovery.advance-screening.site-accepted.v1"
REVOKED_TOPIC = "discovery.advance-screening.site-acceptance-revoked.v1"
ACCEPTED_TYPE = "com.aelev.advance-screening-site-accepted.v1"
REVOKED_TYPE = "com.aelev.advance-screening-site-acceptance-revoked.v1"


class KafkaIssue(Protocol):
    def code(self) -> int: ...


class KafkaMessage(Protocol):
    def error(self) -> KafkaIssue | None: ...

    def value(self) -> bytes: ...


class KafkaConsumer(Protocol):
    def subscribe(self, topics: list[str]) -> None: ...

    def poll(self, timeout: float) -> KafkaMessage | None: ...

    def close(self) -> None: ...


def _string(value: object, code: str) -> str:
    if not isinstance(value, str):
        raise ValueError(code)
    return value


class AcceptanceProjection:
    """In-memory projection rebuilt from the complete retained Kafka log."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, dict[str, str]] = {}
        self._received: set[str] = set()
        self._revoked: set[str] = set()
        self.connected = False
        self.error = "Kafka projection is starting"

    def apply(self, raw: bytes) -> None:
        loaded: object = json.loads(raw)
        if not isinstance(loaded, dict):
            raise ValueError("DSS_ADVANCE_EVENT_INVALID")
        event = cast(dict[str, object], loaded)
        if event.get("source") != "urn:aelev:advance-screening":
            raise ValueError("DSS_ADVANCE_EVENT_SOURCE_INVALID")
        loaded_data = event.get("data")
        if not isinstance(loaded_data, dict):
            raise ValueError("DSS_ADVANCE_EVENT_DATA_INVALID")
        data = cast(dict[str, object], loaded_data)
        event_type = event.get("type")
        site_id = _string(data.get("site_id"), "DSS_ADVANCE_EVENT_IDENTITY_INVALID")
        acceptance_id = _string(
            data.get("acceptance_id"), "DSS_ADVANCE_EVENT_IDENTITY_INVALID"
        )
        with self._lock:
            if event_type == ACCEPTED_TYPE:
                site_url = _string(
                    data.get("site_url"), "DSS_ADVANCE_EVENT_URL_INVALID"
                )
                self._received.add(acceptance_id)
                if acceptance_id in self._revoked:
                    return
                self._items[site_id] = {
                    "site_id": site_id,
                    "site_url": site_url,
                    "acceptance_id": acceptance_id,
                    "recorded_at": str(data.get("recorded_at", event.get("time", ""))),
                    "admission_basis": str(data.get("admission_basis", "UNKNOWN")),
                }
            elif event_type == REVOKED_TYPE:
                self._revoked.add(acceptance_id)
                current = self._items.get(site_id)
                if current is not None and current["acceptance_id"] == acceptance_id:
                    del self._items[site_id]
            else:
                raise ValueError("DSS_ADVANCE_EVENT_TYPE_INVALID")

    def ready(self) -> None:
        with self._lock:
            self.connected = True
            self.error = ""

    def fail(self, reason: str) -> None:
        with self._lock:
            self.connected = False
            self.error = reason[:240]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = sorted(
                (dict(item) for item in self._items.values()),
                key=lambda item: (item["recorded_at"], item["site_id"]),
            )
            return {
                "items": items,
                "count": len(items),
                "received_count": len(self._received),
                "connected": self.connected,
                "error": self.error,
            }


def run_projection(
    projection: AcceptanceProjection, configuration: dict[str, Any]
) -> None:
    """Continuously rebuild and follow the two retained Advance topics."""
    kafka = import_module("confluent_kafka")
    factory = cast(Callable[[dict[str, Any]], KafkaConsumer], kafka.Consumer)
    partition_eof = cast(int, kafka.KafkaError._PARTITION_EOF)
    consumer = factory(configuration)
    consumer.subscribe([ACCEPTED_TOPIC, REVOKED_TOPIC])
    projection.ready()
    try:
        while True:
            message = consumer.poll(1.0)
            if message is None:
                continue
            if message.error():
                issue = message.error()
                if issue is not None and issue.code() == partition_eof:
                    continue
                projection.fail("Kafka read failed")
                continue
            try:
                projection.apply(message.value())
                projection.ready()
            except (ValueError, TypeError, json.JSONDecodeError):
                projection.fail("Invalid Advance Screening event")
    finally:
        consumer.close()
