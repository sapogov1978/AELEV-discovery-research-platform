"""Bounded Kafka adapters: own-store commit precedes every input offset."""

from __future__ import annotations

from typing import Any

from aelev_delivery.journal import DeliveryJournal
from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from sqlalchemy import text

from .events import COMMAND_TOPIC, LIFECYCLE_TOPIC
from .handoff import PUBLICATION_TOPICS
from .queue import Queue


class Intake:
    def __init__(
        self,
        queue: Queue,
        configuration: dict[str, Any],
        *,
        group_id: str = "aelev-advance-screening-intake-v1",
    ) -> None:
        self.queue = queue
        self.consumer = Consumer(
            {
                **configuration,
                "group.id": group_id,
                "enable.auto.commit": False,
                "enable.auto.offset.store": False,
                "auto.offset.reset": "earliest",
                "isolation.level": "read_committed",
                "queued.max.messages.kbytes": 16384,
            }
        )
        self.consumer.subscribe([COMMAND_TOPIC, LIFECYCLE_TOPIC])

    def once(self) -> bool:
        message = self.consumer.poll(0.2)
        if message is None:
            return False
        if message.error() is not None:
            raise KafkaException(message.error())
        try:
            raw = message.value()
            try:
                if not isinstance(raw, bytes):
                    raise ValueError("ASC_INPUT_BYTES_REQUIRED")
                self.queue.accept(message.topic(), "", raw)
            except (ValueError, KeyError, TypeError):
                self.queue.quarantine(
                    f"{message.topic()}:{message.partition()}:{message.offset()}",
                    raw if isinstance(raw, bytes) else b"",
                )
        except Exception:
            self.consumer.seek(
                TopicPartition(message.topic(), message.partition(), message.offset())
            )
            raise
        self.consumer.commit(message=message, asynchronous=False)
        return True

    def close(self) -> None:
        self.consumer.close()


class Outbox:
    def __init__(self, journal: DeliveryJournal, configuration: dict[str, Any]) -> None:
        self.journal = journal
        self.producer = Producer(
            {
                **configuration,
                "enable.idempotence": True,
                "acks": "all",
                "delivery.timeout.ms": 10000,
                "request.timeout.ms": 5000,
                "message.max.bytes": 8_388_608,
            }
        )

    def once(self) -> int:
        with self.journal.engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                            SELECT o.event_id,o.topic,o.partition_key,o.payload FROM
                            stage_outbox o LEFT JOIN stage_job j ON j.job_id=o.job_id
                            WHERE o.published_at IS NULL AND
                              (j.state IS DISTINCT FROM 'CANCELLED' OR
                               convert_from(o.payload,'UTF8')::jsonb
                                   ->'data'->>'action'='CANCEL' OR
                               o.topic IN (
                                'discovery.connector-build-request-revocations.v1',
                                'discovery.advance-screening.site-acceptance-revoked.v1'))
                            ORDER BY o.created_at,o.event_id LIMIT 1
                        """)
                )
                .mappings()
                .all()
            )
        sent: dict[str, bool] = {}

        def delivered(identifier: str) -> Any:
            def callback(error: object, _message: object) -> None:
                sent[identifier] = error is None

            return callback

        for row in rows:
            raw = bytes(row["payload"])
            # Neutral events retain their exact bytes indefinitely in stage_outbox.
            # The recipient-specific archive is only for historical routed streams.
            if row["topic"] not in PUBLICATION_TOPICS:
                self.journal.append(row["topic"], row["partition_key"], raw)
            # Serialize final native dispatch with cancellation/lifecycle.
            # Archive commits above; a crash here only repeats immutable bytes.
            with self.journal.engine.begin() as connection:
                if not Queue.publishable(connection, row["event_id"]):
                    continue
                self.producer.produce(
                    row["topic"],
                    key=row["partition_key"],
                    value=raw,
                    on_delivery=delivered(row["event_id"]),
                )
                self.producer.flush(12)
                if sent.get(row["event_id"]):
                    connection.execute(
                        text("""
                                UPDATE stage_outbox SET
                                published_at=coalesce(published_at,now()) WHERE
                                event_id=:id
                            """),
                        {"id": row["event_id"]},
                    )
            if not sent.get(row["event_id"]):
                break  # Broker outage stays inside one bounded dispatch.
        return sum(sent.values())

    def close(self) -> None:
        self.producer.flush(12)
