"""Declarative provisioning for Kafka topics owned by Base Screening."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from aelev_delivery.journal import ACK_TOPIC, DELIVERY_TOPIC, REPLAY_TOPIC
from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

OWNED_TOPIC = "discovery.stage-commands.v1"
OWNED_TOPICS = (OWNED_TOPIC,)
SHARED_DELIVERY_TOPICS = (DELIVERY_TOPIC, ACK_TOPIC, REPLAY_TOPIC)
REQUIRED_TOPICS = (*OWNED_TOPICS, *SHARED_DELIVERY_TOPICS)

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
    """Prepare owner output and shared delivery transport; reject all drift."""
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
    missing = [name for name in REQUIRED_TOPICS if name not in metadata.topics]
    if missing:
        created = admin.create_topics(
            [
                NewTopic(
                    name,
                    num_partitions=partitions,
                    replication_factor=replication_factor,
                    config=expected_configuration,
                )
                for name in missing
            ]
        )
        for name in missing:
            try:
                created[name].result(timeout=30)
            except KafkaException as error:
                if (
                    not error.args
                    or not isinstance(error.args[0], KafkaError)
                    or error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS
                ):
                    raise
                # Another participant may create the shared topic concurrently.
                # Its topology and configuration must still pass below.
            LOGGER.info(
                "base_screening_topic_available",
                extra={"topic": name, "outcome": "SUCCEEDED"},
            )

    metadata = admin.list_topics(timeout=15)
    for name in REQUIRED_TOPICS:
        topic = metadata.topics.get(name)
        if topic is None or getattr(topic, "error", None) is not None:
            raise RuntimeError(f"BSS_TOPIC_UNAVAILABLE:{name}")
        actual_partitions = topic.partitions
        if len(actual_partitions) != partitions or any(
            len(partition.replicas) != replication_factor
            for partition in actual_partitions.values()
        ):
            raise RuntimeError(f"BSS_TOPIC_TOPOLOGY_MISMATCH:{name}")

        resource = ConfigResource(ConfigResource.Type.TOPIC, name)
        described = admin.describe_configs([resource])[resource].result(timeout=15)
        actual_configuration = {key: entry.value for key, entry in described.items()}
        mismatches = {
            key: (actual_configuration.get(key), value)
            for key, value in expected_configuration.items()
            if actual_configuration.get(key) != value
        }
        if mismatches:
            raise RuntimeError(f"BSS_TOPIC_CONFIG_MISMATCH:{name}:{mismatches}")
