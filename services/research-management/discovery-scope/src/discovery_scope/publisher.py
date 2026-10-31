"""Idempotent Kafka delivery of the Discovery Scope transactional outbox."""

from __future__ import annotations

import os
import time
from importlib import import_module
from pathlib import Path
from typing import Any, cast

from sqlalchemy.exc import OperationalError

from .storage import Repository, database_url

HEALTH_PATH = Path("/tmp/aelev-discovery-scope-outbox-heartbeat")
DATABASE_RETRY_SECONDS = 5.0


def mark_health(path: Path = HEALTH_PATH) -> None:
    """Persist process-local liveness without claiming dependency readiness."""
    if path.is_symlink():
        raise RuntimeError("DSC_OUTBOX_HEALTH_PATH_INVALID")
    path.touch(mode=0o600)


def configuration() -> dict[str, object]:
    protocol = os.environ.get("AELEV_DSC_KAFKA_SECURITY_PROTOCOL", "SSL")
    if protocol not in {"PLAINTEXT", "SSL"}:
        raise ValueError("DSC_KAFKA_PROTOCOL_INVALID")
    if (
        protocol == "PLAINTEXT"
        and os.environ.get("AELEV_DSC_ENVIRONMENT", "production") != "local"
    ):
        raise ValueError("DSC_KAFKA_TLS_REQUIRED")
    value: dict[str, object] = {
        "bootstrap.servers": os.environ.get(
            "AELEV_DSC_KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"
        ),
        "security.protocol": protocol,
        "client.id": "discovery-scope-outbox",
        "enable.idempotence": True,
        "acks": "all",
    }
    if protocol == "SSL":
        value.update(
            {
                "ssl.ca.location": os.environ["AELEV_DSC_KAFKA_CA_FILE"],
                "ssl.certificate.location": os.environ[
                    "AELEV_DSC_KAFKA_CLIENT_CERT_FILE"
                ],
                "ssl.key.location": os.environ["AELEV_DSC_KAFKA_CLIENT_KEY_FILE"],
            }
        )
    return value


def run() -> None:
    kafka = import_module("confluent_kafka")
    producer = kafka.Producer(cast(dict[str, Any], configuration()))
    repository: Repository | None = None
    while True:
        mark_health()
        try:
            if repository is None:
                repository = Repository(database_url())
                repository.verify_schema()
            repository.heartbeat("outbox")
            item = repository.next_outbox()
            if item is None:
                producer.poll(0)
                time.sleep(0.5)
                continue
            result: list[object] = []

            def callback(
                error: object,
                message: object,
                results: list[object] = result,
            ) -> None:
                results.append(error or message)

            producer.produce(
                cast(str, item["topic"]),
                key=cast(str, item["partition_key"]).encode(),
                value=cast(bytes, item["payload"]),
                on_delivery=callback,
            )
            remaining = producer.flush(30)
            if remaining or not result or isinstance(result[0], kafka.KafkaError):
                raise RuntimeError("DSC_KAFKA_PUBLISH_FAILED")
            repository.mark_published(cast(str, item["event_id"]))
        except OperationalError:
            if repository is not None:
                repository.engine.dispose()
            repository = None
            producer.poll(0)
            time.sleep(DATABASE_RETRY_SECONDS)
