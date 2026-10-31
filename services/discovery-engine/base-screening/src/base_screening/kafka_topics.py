"""Declarative provisioning for Kafka topics owned by Base Screening."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

OWNED_TOPIC = "discovery.stage-commands.v1"
OWNED_TOPICS = (OWNED_TOPIC,)

LOGGER = logging.getLogger(__name__)


def provision_owned_topics(
    kafka_configuration: Mapping[str, object],
    *,
    partitions: int,
    replication_factor: int,
    max_message_bytes: int,
    min_insync_replicas: int,
    admin_factory: Callable[[dict[str, object]], Any] = AdminClient,
) -> None:
    """Create the exact owner topic and fail closed on configuration drift."""
    if partitions < 1:
        raise ValueError("topic partitions must be positive")
    if replication_factor < 1:
        raise ValueError("topic replication factor must be positive")
    if max_message_bytes < 1:
        raise ValueError("topic max message bytes must be positive")
    if not 1 <= min_insync_replicas <= replication_factor:
        raise ValueError(
            "topic minimum in-sync replicas must be positive and not exceed "
            "replication factor"
        )
    expected_configuration = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": str(max_message_bytes),
        "min.insync.replicas": str(min_insync_replicas),
    }
    admin = admin_factory(dict(kafka_configuration))
    metadata = admin.list_topics(timeout=15)
    if OWNED_TOPIC not in metadata.topics:
        created = admin.create_topics(
            [
                NewTopic(
                    OWNED_TOPIC,
                    num_partitions=partitions,
                    replication_factor=replication_factor,
                    config=expected_configuration,
                )
            ]
        )
        created[OWNED_TOPIC].result(timeout=30)
        LOGGER.info(
            "base_screening_topic_created",
            extra={"topic": OWNED_TOPIC, "outcome": "SUCCEEDED"},
        )

    metadata = admin.list_topics(timeout=15)
    topic = metadata.topics.get(OWNED_TOPIC)
    if topic is None or getattr(topic, "error", None) is not None:
        raise RuntimeError(f"BSS_TOPIC_UNAVAILABLE:{OWNED_TOPIC}")
    actual_partitions = topic.partitions
    if len(actual_partitions) != partitions or any(
        len(partition.replicas) != replication_factor
        for partition in actual_partitions.values()
    ):
        raise RuntimeError(f"BSS_TOPIC_TOPOLOGY_MISMATCH:{OWNED_TOPIC}")

    resource = ConfigResource(ConfigResource.Type.TOPIC, OWNED_TOPIC)
    described = admin.describe_configs([resource])[resource].result(timeout=15)
    actual_configuration = {key: entry.value for key, entry in described.items()}
    mismatches = {
        key: (actual_configuration.get(key), value)
        for key, value in expected_configuration.items()
        if actual_configuration.get(key) != value
    }
    if mismatches:
        raise RuntimeError(f"BSS_TOPIC_CONFIG_MISMATCH:{OWNED_TOPIC}:{mismatches}")
