from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from contextlib import suppress
from typing import cast

from confluent_kafka import Consumer, KafkaError, KafkaException, Message, Producer
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagate import extract

from base_screening import health_heartbeat as health
from base_screening.contracts import (
    EXPECTED_TOPIC,
    KafkaCoordinate,
    parse_delta_batch,
)
from base_screening.observability import measured_stage
from base_screening.repository import Repository

LOGGER = logging.getLogger(__name__)
TRACER = trace.get_tracer(__name__)
LIFECYCLE_TOPIC = "discovery.domain-delegation-lifecycle.v1"


def _delivery_callback(errors: list[str]):
    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            errors.append(type(error).__name__)

    return delivered


class DeltaConsumer:
    def __init__(
        self, configuration: str | Mapping[str, object], group_id: str
    ) -> None:
        values = _kafka_values(configuration)
        values.update(
            {
                "group.id": group_id,
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                "isolation.level": "read_committed",
            }
        )
        self._consumer = Consumer(values)
        self._consumer.subscribe([EXPECTED_TOPIC, LIFECYCLE_TOPIC])

    def run_once(self, repository: Repository, timeout: float) -> bool:
        message = self._poll(timeout)
        if message is None:
            return False
        raw = message.value()
        if not isinstance(raw, bytes):
            raw = b"" if raw is None else bytes(raw)
        coordinate = KafkaCoordinate(
            topic=message.topic(),
            partition=message.partition(),
            offset=message.offset(),
        )
        if coordinate.topic == LIFECYCLE_TOPIC:
            try:
                from base_screening.delegation_lifecycle import accept_lifecycle

                accept_lifecycle(repository, raw)
            except ValueError as error:
                repository.quarantine(coordinate, raw, str(error))
                LOGGER.error(
                    "delegation_lifecycle_quarantined",
                    extra={
                        "operation": "consume_delegation_lifecycle",
                        "outcome": "QUARANTINED",
                        "reason_code": str(error),
                        "topic": coordinate.topic,
                        "partition": coordinate.partition,
                        "offset": coordinate.offset,
                    },
                )
            with health.operation("kafka"):
                self._consumer.commit(message=message, asynchronous=False)
            return True
        try:
            batch = parse_delta_batch(raw, coordinate)
        except ValueError as error:
            repository.quarantine(coordinate, raw, str(error))
            LOGGER.error(
                "domain_delta_quarantined",
                extra={
                    "operation": "consume_domain_delta",
                    "outcome": "QUARANTINED",
                    "reason_code": str(error),
                    "topic": coordinate.topic,
                    "partition": coordinate.partition,
                    "offset": coordinate.offset,
                },
            )
        else:
            context = (
                extract({"traceparent": batch.traceparent})
                if batch.traceparent is not None
                else None
            )
            with TRACER.start_as_current_span(
                "base_screening.consume_domain_delta", context=context
            ) as span:
                span.set_attribute("messaging.system", "kafka")
                span.set_attribute("messaging.destination.name", coordinate.topic)
                span.set_attribute("messaging.kafka.offset", coordinate.offset)
                span.set_attribute("aelev.event.id", batch.event_id)
                repository.accept(batch, coordinate)
                LOGGER.info(
                    "domain_delta_accepted",
                    extra={
                        "operation": "consume_domain_delta",
                        "outcome": "ACCEPTED",
                        "event_id": batch.event_id,
                        "zone_name": batch.zone_name,
                        "batch_index": batch.batch_index,
                        "changes": len(batch.changes),
                        "topic": coordinate.topic,
                        "partition": coordinate.partition,
                        "offset": coordinate.offset,
                    },
                )
        with health.operation("kafka"):
            self._consumer.commit(message=message, asynchronous=False)
        return True

    def _poll(self, timeout: float) -> Message | None:
        with health.operation("kafka"):
            message = self._consumer.poll(timeout)
        if message is None:
            return None
        error = message.error()
        if error is None:
            return message
        if error.code() == KafkaError._PARTITION_EOF:
            return None
        raise KafkaException(error)

    def close(self) -> None:
        self._consumer.close()


class OutboxPublisher:
    def __init__(self, configuration: str | Mapping[str, object]) -> None:
        values = _kafka_values(configuration)
        values.update({"enable.idempotence": True, "acks": "all"})
        self._producer = Producer(values)

    @measured_stage("outbox.publish")
    def run_once(self, repository: Repository, limit: int = 100) -> int:
        if not 1 <= limit <= 1000:
            raise ValueError("outbox batch limit is invalid")
        events = repository.pending_outbox(limit)
        acknowledged: dict[str, bool] = {}

        def callback(event_id: str):
            def delivered(error: KafkaError | None, _: Message) -> None:
                acknowledged[event_id] = error is None

            return delivered

        for event in events:
            try:
                self._producer.produce(
                    event.topic,
                    key=event.partition_key.encode(),
                    value=event.payload,
                    on_delivery=callback(event.event_id),
                )
            except Exception:
                acknowledged[event.event_id] = False
        if events:
            with suppress(Exception):
                # A single bounded acknowledgement stage for the whole batch.
                # A flush error cannot erase individual success callbacks.
                self._producer.flush(10)
        published = 0
        for event in events:
            if acknowledged.get(event.event_id) is True:
                repository.mark_outbox_published(event.event_id)
                published += 1
            else:
                repository.mark_outbox_failed(
                    event.event_id, "KAFKA_PUBLICATION_FAILED"
                )
        return published

    def close(self) -> None:
        self._producer.flush(10)


def _event_context(payload: bytes) -> Context | None:
    try:
        event = cast(dict[str, object], json.loads(payload))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    traceparent = event.get("traceparent")
    if not isinstance(traceparent, str):
        return None
    return extract({"traceparent": traceparent})


def _kafka_values(configuration: str | Mapping[str, object]) -> dict[str, object]:
    if isinstance(configuration, str):
        return {"bootstrap.servers": configuration}
    return dict(configuration)
