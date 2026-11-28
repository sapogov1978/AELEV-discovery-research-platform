"""Durable Kafka intake: persist before committing the consumed offset."""

from __future__ import annotations

import os
import time
from importlib import import_module
from typing import Any, cast

from .contracts import (
    ACCEPTED_TOPIC,
    REVOKED_TOPIC,
    SCOPE_TOPIC,
    SCOPE_V2_TOPIC,
    USER_ADMITTED_TOPIC,
    USER_REVOKED_TOPIC,
    USER_TARGET_ADMITTED_TOPIC,
    USER_TARGET_REVOKED_TOPIC,
)
from .health_heartbeat import monitor, operation, progress
from .policy_projection import POLICY_TOPICS, PolicyProjection
from .storage import Repository, database_url


def configuration() -> dict[str, Any]:
    result: dict[str, Any] = {
        "bootstrap.servers": os.environ["AELEV_DSS_KAFKA_BOOTSTRAP_SERVERS"],
        "group.id": os.environ.get(
            "AELEV_DSS_KAFKA_CONSUMER_GROUP", "deep-screening-intake-v1"
        ),
        "client.id": "deep-screening-consumer",
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        "isolation.level": "read_committed",
        "security.protocol": os.environ.get("AELEV_DSS_KAFKA_SECURITY_PROTOCOL", "SSL"),
    }
    if result["security.protocol"] == "SSL":
        result.update(
            {
                "ssl.ca.location": os.environ["AELEV_DSS_KAFKA_CA_FILE"],
                "ssl.certificate.location": os.environ[
                    "AELEV_DSS_KAFKA_CLIENT_CERT_FILE"
                ],
                "ssl.key.location": os.environ["AELEV_DSS_KAFKA_CLIENT_KEY_FILE"],
                "ssl.endpoint.identification.algorithm": "https",
            }
        )
    elif os.environ.get("AELEV_DSS_ENVIRONMENT", "production") != "local":
        raise ValueError("DSS_KAFKA_TLS_REQUIRED")
    return result


def run() -> None:
    repository = Repository(database_url())
    repository.verify_schema()
    kafka = import_module("confluent_kafka")
    policies = PolicyProjection(repository.engine)
    consumer = kafka.Consumer(configuration())
    consumer.subscribe(
        [
            ACCEPTED_TOPIC,
            REVOKED_TOPIC,
            SCOPE_TOPIC,
            USER_ADMITTED_TOPIC,
            USER_REVOKED_TOPIC,
            SCOPE_V2_TOPIC,
            USER_TARGET_ADMITTED_TOPIC,
            USER_TARGET_REVOKED_TOPIC,
            *POLICY_TOPICS,
        ]
    )
    try:
        with monitor("consumer"):
            while True:
                progress()
                with operation("database"):
                    running = repository.desired_state("consumer")[0] == "RUNNING"
                if not running:
                    time.sleep(1)
                    continue
                with operation("kafka"):
                    message = consumer.poll(1.0)
                if message is None:
                    continue
                if message.error():
                    if message.error().code() == kafka.KafkaError._PARTITION_EOF:
                        continue
                    raise RuntimeError("DSS_KAFKA_CONSUME_FAILED")
                raw = cast(bytes, message.value())
                with operation("database"):
                    try:
                        if message.topic() in POLICY_TOPICS:
                            policies.ingest(
                                raw,
                                topic=message.topic(),
                                partition=message.partition(),
                                offset=message.offset(),
                            )
                        else:
                            repository.ingest(raw)
                    except (ValueError, TypeError) as error:
                        repository.quarantine(
                            raw, str(error) or "DSS_INPUT_EVENT_INVALID"
                        )
                with operation("kafka"):
                    consumer.commit(message=message, asynchronous=False)
    finally:
        consumer.close()
