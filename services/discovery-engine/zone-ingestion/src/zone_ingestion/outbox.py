"""At-least-once Kafka publication from the durable local outbox."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from confluent_kafka import Producer

from .health_heartbeat import operation, progress
from .observability import measured_stage
from .repository import ZoneRepository

LOGGER = logging.getLogger(__name__)


class OutboxPublisher:
    def __init__(self, repository: ZoneRepository, producer: Producer) -> None:
        self._repository = repository
        self._producer = producer

    def publish_once(self, limit: int = 100) -> int:
        rows = self._repository.pending_outbox(limit)
        if not rows:
            return 0
        with measured_stage("outbox.publish", event_count=len(rows)):
            return self._publish(rows)

    def _publish(self, rows: list[dict[str, Any]]) -> int:
        """Publish one non-empty bounded batch and persist broker acknowledgements."""
        delivery: dict[str, Exception | None] = {}
        with operation("kafka"):
            for row in rows:
                self._producer.produce(
                    str(row["topic"]),
                    key=str(row["aggregate_key"]).encode(),
                    value=json.dumps(row["payload"], separators=(",", ":")).encode(),
                    on_delivery=_delivery_callback(delivery, str(row["event_id"])),
                    headers={"content-type": "application/cloudevents+json"},
                )
                progress()
            self._producer.flush(30)
        published = tuple(
            str(row["event_id"])
            for row in rows
            if str(row["event_id"]) in delivery
            and delivery[str(row["event_id"])] is None
        )
        self._repository.mark_outbox_published_many(published)
        if len(delivery) != len(rows):
            raise TimeoutError(
                "Kafka delivery callback was not invoked for every event"
            )
        errors = tuple(error for error in delivery.values() if error is not None)
        if errors:
            raise errors[0]
        return len(published)


def _delivery_callback(
    result: dict[str, Exception | None], event_id: str
) -> Callable[[Exception | None, object], None]:
    def callback(error: Exception | None, _message: object) -> None:
        result[event_id] = error

    return callback
