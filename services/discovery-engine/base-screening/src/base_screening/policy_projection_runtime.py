"""Durably consume PMS snapshots and localizations before Kafka offsets."""

from __future__ import annotations

import signal
from threading import Event
from typing import TYPE_CHECKING

from confluent_kafka import Consumer, KafkaException, Message, TopicPartition
from sqlalchemy.exc import SQLAlchemyError

from base_screening import health_heartbeat as health
from base_screening.contracts import KafkaCoordinate
from base_screening.policy_projection import (
    LOCALIZATION_RESULT_TOPIC,
    LOCALIZATION_RESULT_TOPIC_V4,
    PUBLISHED_TOPIC,
    PUBLISHED_TOPIC_V4,
    accept_localization_provided,
    accept_policy_published,
)

if TYPE_CHECKING:
    from base_screening.repository import Repository


def consume_policy_projections(
    repository: Repository, configuration: dict[str, object]
) -> None:
    consumer = Consumer(
        {
            **configuration,
            "group.id": "aelev-base-screening-policy-projection-v4",
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
        }
    )
    consumer.subscribe(
        [
            PUBLISHED_TOPIC,
            LOCALIZATION_RESULT_TOPIC,
            PUBLISHED_TOPIC_V4,
            LOCALIZATION_RESULT_TOPIC_V4,
        ]
    )
    deferred: dict[tuple[str, int], Message] = {}
    stopped = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _sig, _frame: stopped.set())
    try:
        while not stopped.is_set():
            health.progress()
            with health.operation("kafka"):
                message = consumer.poll(1)
            if message is None:
                continue
            if message.error() is not None:
                raise KafkaException(message.error())
            raw = message.value() or b""
            try:
                if message.topic() in {PUBLISHED_TOPIC, PUBLISHED_TOPIC_V4}:
                    accept_policy_published(
                        repository._engine,  # pyright: ignore[reportPrivateUsage]
                        raw,
                        topic=message.topic(),
                        partition=message.partition(),
                        offset=message.offset(),
                    )
                    for coordinate, pending in list(deferred.items()):
                        try:
                            accept_localization_provided(
                                repository._engine,  # pyright: ignore[reportPrivateUsage]
                                pending.value() or b"",
                                topic=pending.topic(),
                                partition=pending.partition(),
                                offset=pending.offset(),
                            )
                        except ValueError as error:
                            if str(error) == "POLICY_LOCALIZATION_SNAPSHOT_MISSING":
                                continue
                            repository.quarantine(
                                KafkaCoordinate(
                                    pending.topic(),
                                    pending.partition(),
                                    pending.offset(),
                                ),
                                pending.value() or b"",
                                str(error)[:128],
                            )
                        with health.operation("kafka"):
                            consumer.commit(message=pending, asynchronous=False)
                        consumer.resume(
                            [TopicPartition(pending.topic(), pending.partition())]
                        )
                        del deferred[coordinate]
                else:
                    accept_localization_provided(
                        repository._engine,  # pyright: ignore[reportPrivateUsage]
                        raw,
                        topic=message.topic(),
                        partition=message.partition(),
                        offset=message.offset(),
                    )
            except ValueError as error:
                if str(error) == "POLICY_LOCALIZATION_SNAPSHOT_MISSING":
                    coordinate = (message.topic(), message.partition())
                    deferred[coordinate] = message
                    consumer.pause(
                        [TopicPartition(message.topic(), message.partition())]
                    )
                    continue
                repository.quarantine(
                    KafkaCoordinate(
                        message.topic(), message.partition(), message.offset()
                    ),
                    raw,
                    str(error)[:128],
                )
            except SQLAlchemyError:
                raise RuntimeError("POLICY_PROJECTION_STORAGE_UNAVAILABLE") from None
            with health.operation("kafka"):
                consumer.commit(message=message, asynchronous=False)
    finally:
        consumer.close()
