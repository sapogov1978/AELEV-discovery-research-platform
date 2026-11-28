"""Separate deployment task for the Kafka topics owned by Deep Screening."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

from .contracts import (
    PACKAGE_REVOKED_TOPIC,
    PACKAGE_TOPIC,
    PACKAGE_V2_REVOKED_TOPIC,
    PACKAGE_V4_REVOKED_TOPIC,
    PACKAGE_V4_TOPIC,
)

PACKAGE_V2_TOPIC = "discovery.sensor-surface-packages.v2"
PACKAGE_V3_TOPIC = "discovery.sensor-surface-packages.v3"
PACKAGE_V3_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v3"
OWNED_TOPICS = (
    PACKAGE_V2_TOPIC,
    PACKAGE_V2_REVOKED_TOPIC,
    PACKAGE_V3_TOPIC,
    PACKAGE_V3_REVOKED_TOPIC,
    PACKAGE_V4_TOPIC,
    PACKAGE_V4_REVOKED_TOPIC,
    PACKAGE_TOPIC,
    PACKAGE_REVOKED_TOPIC,
)


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"DSS_REQUIRED_SETTING_MISSING:{name}")
    return value


def topic_profile(
    partitions: int,
    replication: int,
    min_isr: int,
    max_message_bytes: int,
) -> dict[str, str]:
    declaration = json.loads(
        (Path(__file__).resolve().parents[2] / "kafka" / "topics.json").read_bytes()
    )
    if (
        declaration.get("owner") != "deep-screening"
        or set(declaration.get("topics", ())) != set(OWNED_TOPICS)
        or partitions < 1
        or replication < 1
        or not 1 <= min_isr <= replication
        or max_message_bytes < 950_000
    ):
        raise ValueError("DSS_TOPIC_DECLARATION_INVALID")
    if declaration.get("config") != {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
    }:
        raise ValueError("DSS_TOPIC_DECLARATION_INVALID")
    return {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": str(max_message_bytes),
        "min.insync.replicas": str(min_isr),
    }


def deployment_configuration() -> dict[str, object]:
    protocol = required("AELEV_DSS_KAFKA_SECURITY_PROTOCOL")
    if protocol not in {"PLAINTEXT", "SSL"}:
        raise RuntimeError("DSS_TOPIC_PROVISIONER_PROTOCOL_INVALID")
    if protocol == "PLAINTEXT" and required("AELEV_DSS_ENVIRONMENT") != "local":
        raise RuntimeError("DSS_TOPIC_PROVISIONER_TLS_REQUIRED")
    configuration: dict[str, object] = {
        "bootstrap.servers": required("AELEV_DSS_KAFKA_BOOTSTRAP_SERVERS"),
        "security.protocol": protocol,
        "client.id": "deep-screening-topic-provisioner",
    }
    if protocol == "SSL":
        configuration.update(
            {
                "ssl.endpoint.identification.algorithm": "https",
                "ssl.ca.location": required("AELEV_DSS_KAFKA_ADMIN_CA_FILE"),
                "ssl.certificate.location": required(
                    "AELEV_DSS_KAFKA_ADMIN_CLIENT_CERT_FILE"
                ),
                "ssl.key.location": required("AELEV_DSS_KAFKA_ADMIN_CLIENT_KEY_FILE"),
            }
        )
    return configuration


def _check_topic(
    admin: Any,
    metadata: Any,
    name: str,
    *,
    partitions: int,
    replication: int,
    min_isr: int,
    expected: Mapping[str, str],
) -> None:
    topic = metadata.topics.get(name)
    if topic is None or topic.error is not None:
        raise RuntimeError(f"DSS_TOPIC_UNAVAILABLE:{name}")
    if len(topic.partitions) != partitions or any(
        len(partition.replicas) != replication
        or partition.leader < 0
        or len(partition.isrs) < min_isr
        for partition in topic.partitions.values()
    ):
        raise RuntimeError(f"DSS_TOPIC_TOPOLOGY_MISMATCH:{name}")
    resource = ConfigResource(ConfigResource.Type.TOPIC, name)
    described = admin.describe_configs([resource])[resource].result(timeout=15)
    if any(
        key not in described or described[key].value != value
        for key, value in expected.items()
    ):
        raise RuntimeError(f"DSS_TOPIC_CONFIG_MISMATCH:{name}")


def run() -> None:
    partitions = int(required("AELEV_DSS_TOPIC_PARTITIONS"))
    replication = int(required("AELEV_DSS_TOPIC_REPLICATION_FACTOR"))
    min_isr = int(required("AELEV_DSS_TOPIC_MIN_INSYNC_REPLICAS"))
    expected = topic_profile(
        partitions,
        replication,
        min_isr,
        int(required("AELEV_DSS_TOPIC_MAX_MESSAGE_BYTES")),
    )
    admin = AdminClient(deployment_configuration())
    metadata = admin.list_topics(timeout=15)
    for name in OWNED_TOPICS:
        if name in metadata.topics:
            _check_topic(
                admin,
                metadata,
                name,
                partitions=partitions,
                replication=replication,
                min_isr=min_isr,
                expected=expected,
            )
    missing = [name for name in OWNED_TOPICS if name not in metadata.topics]
    if missing:
        futures = admin.create_topics(
            [
                NewTopic(
                    name,
                    num_partitions=partitions,
                    replication_factor=replication,
                    config=expected,
                )
                for name in missing
            ]
        )
        for name in missing:
            futures[name].result(timeout=30)
    deadline = time.monotonic() + 15
    while True:
        metadata = admin.list_topics(timeout=2)
        if all(
            name in metadata.topics and metadata.topics[name].error is None
            for name in OWNED_TOPICS
        ):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("DSS_TOPIC_METADATA_NOT_READY")
        time.sleep(0.25)
    for name in OWNED_TOPICS:
        _check_topic(
            admin,
            metadata,
            name,
            partitions=partitions,
            replication=replication,
            min_isr=min_isr,
            expected=expected,
        )
