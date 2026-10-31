"""Idempotent owner-local Kafka outbox publisher."""

from __future__ import annotations

import time
from importlib import import_module
from typing import Any, cast

from .consumer import configuration
from .health_heartbeat import monitor, operation, progress
from .storage import Repository, database_url


def run() -> None:
    repository = Repository(database_url())
    repository.verify_schema()
    producer_config: dict[str, Any] = {
        key: value
        for key, value in configuration().items()
        if key
        not in {
            "group.id",
            "enable.auto.commit",
            "auto.offset.reset",
            "isolation.level",
        }
    }
    producer_config.update(
        {
            "client.id": "deep-screening-outbox",
            "enable.idempotence": True,
            "acks": "all",
        }
    )
    kafka = import_module("confluent_kafka")
    producer = kafka.Producer(producer_config)
    with monitor("outbox"):
        while True:
            progress()
            with operation("database"):
                running = repository.desired_state("outbox")[0] == "RUNNING"
                item = repository.next_outbox() if running else None
            if not running:
                time.sleep(1)
                continue
            if item is None:
                producer.poll(0)
                time.sleep(0.5)
                continue
            delivered: list[object] = []

            def callback(
                error: object,
                message: object,
                results: list[object] = delivered,
            ) -> None:
                results.append(error or message)

            with operation("kafka"):
                producer.produce(
                    cast(str, item["topic"]),
                    key=cast(str, item["partition_key"]).encode(),
                    value=cast(bytes, item["payload"]),
                    on_delivery=callback,
                )
                remaining = producer.flush(30)
            if remaining or not delivered or isinstance(delivered[0], kafka.KafkaError):
                raise RuntimeError("DSS_KAFKA_PUBLISH_FAILED")
            with operation("database"):
                repository.mark_published(cast(str, item["event_id"]))
