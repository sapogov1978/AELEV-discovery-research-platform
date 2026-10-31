"""Bounded publication and telemetry behavior for the Zone Ingestion outbox."""

from __future__ import annotations

from typing import Any, cast

from zone_ingestion.outbox import OutboxPublisher


class _Repository:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.published: tuple[str, ...] = ()

    def pending_outbox(self, _limit: int) -> list[dict[str, Any]]:
        return self.rows

    def mark_outbox_published_many(self, event_ids: tuple[str, ...]) -> None:
        self.published = event_ids


class _Producer:
    def __init__(self) -> None:
        self.produced = 0
        self.flushed = 0

    def produce(self, *_args: object, **kwargs: Any) -> None:
        self.produced += 1
        kwargs["on_delivery"](None, object())

    def flush(self, _timeout: int) -> None:
        self.flushed += 1


def test_empty_outbox_does_not_emit_a_publish_stage() -> None:
    repository = _Repository([])
    producer = _Producer()
    publisher = OutboxPublisher(cast(Any, repository), cast(Any, producer))

    assert publisher.publish_once() == 0
    assert producer.produced == 0
    assert producer.flushed == 0


def test_nonempty_outbox_persists_successful_broker_acknowledgement() -> None:
    repository = _Repository(
        [
            {
                "topic": "discovery.domain-delegation-deltas.v1",
                "aggregate_key": "gov",
                "event_id": "event-1",
                "payload": {"id": "event-1"},
            }
        ]
    )
    producer = _Producer()
    publisher = OutboxPublisher(cast(Any, repository), cast(Any, producer))

    assert publisher.publish_once() == 1
    assert producer.produced == 1
    assert producer.flushed == 1
    assert repository.published == ("event-1",)
