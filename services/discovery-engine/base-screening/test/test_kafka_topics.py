from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import ConfigResource

from base_screening.kafka_topics import (
    OWNED_TOPIC,
    REQUIRED_TOPICS,
    SHARED_DELIVERY_TOPICS,
    provision_owned_topics,
)


@dataclass
class _Partition:
    replicas: tuple[int, ...] = (1,)


@dataclass
class _Topic:
    partitions: dict[int, _Partition]
    error: object | None = None


@dataclass
class _Metadata:
    topics: dict[str, _Topic]


@dataclass
class _ConfigEntry:
    value: str


class _Future:
    def __init__(self, result: object = None) -> None:
        self._result = result

    def result(self, timeout: int) -> object:
        assert timeout in {15, 30}
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _Admin:
    def __init__(self, configuration: dict[str, object]) -> None:
        self.configuration = configuration
        self.topics: dict[str, _Topic] = {}
        self.created: list[Any] = []
        self.creation_error: Exception | None = None
        self.values = {
            "cleanup.policy": "delete",
            "retention.ms": "-1",
            "retention.bytes": "-1",
            "max.message.bytes": "8388608",
            "min.insync.replicas": "1",
        }
        self.topic_values: dict[str, dict[str, str]] = {}

    def list_topics(self, timeout: int) -> _Metadata:
        assert timeout == 15
        return _Metadata(self.topics.copy())

    def create_topics(self, topics: list[Any]) -> dict[str, _Future]:
        self.created.extend(topics)
        for topic in topics:
            self.topics[topic.topic] = _Topic(
                {number: _Partition() for number in range(6)}
            )
        return {topic.topic: _Future(self.creation_error) for topic in topics}

    def describe_configs(
        self, resources: list[ConfigResource]
    ) -> dict[ConfigResource, _Future]:
        return {
            resource: _Future(
                {
                    key: _ConfigEntry(value)
                    for key, value in self.topic_values.get(
                        resource.name, self.values
                    ).items()
                }
            )
            for resource in resources
        }


def test_provisioner_creates_owner_output_and_required_delivery_transport() -> None:
    admin = _Admin({})

    provision_owned_topics(
        {"bootstrap.servers": "kafka:9092"},
        partitions=6,
        replication_factor=1,
        max_message_bytes=8388608,
        min_insync_replicas=1,
        admin_factory=lambda configuration: (
            admin
            if configuration["bootstrap.servers"] == "kafka:9092"
            else pytest.fail("unexpected configuration")
        ),
    )

    assert {topic.topic for topic in admin.created} == set(REQUIRED_TOPICS)


def test_provisioner_rejects_existing_configuration_drift() -> None:
    admin = _Admin({})
    admin.topics = {
        name: _Topic({number: _Partition() for number in range(6)})
        for name in REQUIRED_TOPICS
    }
    admin.values["retention.ms"] = "604800000"

    with pytest.raises(RuntimeError, match="BSS_TOPIC_CONFIG_MISMATCH"):
        provision_owned_topics(
            {"bootstrap.servers": "kafka:9092"},
            partitions=6,
            replication_factor=1,
            max_message_bytes=8388608,
            min_insync_replicas=1,
            admin_factory=lambda _: admin,
        )


def test_existing_owner_topic_is_preserved_when_delivery_topics_are_absent() -> None:
    admin = _Admin({})
    existing = _Topic({number: _Partition() for number in range(6)})
    admin.topics[OWNED_TOPIC] = existing
    provision_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        max_message_bytes=8388608,
        min_insync_replicas=1,
        admin_factory=lambda _: admin,
    )
    assert {topic.topic for topic in admin.created} == set(SHARED_DELIVERY_TOPICS)
    assert admin.topics[OWNED_TOPIC] is existing


@pytest.mark.parametrize("name", SHARED_DELIVERY_TOPICS)
def test_existing_delivery_topic_drift_is_rejected(name: str) -> None:
    admin = _Admin({})
    admin.topics = {
        topic: _Topic({number: _Partition() for number in range(6)})
        for topic in REQUIRED_TOPICS
    }
    admin.topic_values[name] = admin.values | {"retention.ms": "604800000"}
    with pytest.raises(RuntimeError, match="BSS_TOPIC_CONFIG_MISMATCH:" + name):
        provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            max_message_bytes=8388608,
            min_insync_replicas=1,
            admin_factory=lambda _: admin,
        )
    assert admin.created == []


def test_concurrent_shared_topic_creation_is_verified() -> None:
    admin = _Admin({})
    admin.creation_error = KafkaException(KafkaError(KafkaError.TOPIC_ALREADY_EXISTS))
    provision_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        max_message_bytes=8388608,
        min_insync_replicas=1,
        admin_factory=lambda _: admin,
    )
    assert set(admin.topics) == set(REQUIRED_TOPICS)


def test_concurrent_topic_creation_does_not_mask_configuration_drift() -> None:
    admin = _Admin({})
    admin.creation_error = KafkaException(KafkaError(KafkaError.TOPIC_ALREADY_EXISTS))
    admin.topic_values[SHARED_DELIVERY_TOPICS[0]] = admin.values | {
        "min.insync.replicas": "2"
    }
    with pytest.raises(RuntimeError, match="BSS_TOPIC_CONFIG_MISMATCH"):
        provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            max_message_bytes=8388608,
            min_insync_replicas=1,
            admin_factory=lambda _: admin,
        )


def test_other_kafka_creation_errors_are_not_suppressed() -> None:
    admin = _Admin({})
    admin.creation_error = KafkaException(KafkaError(KafkaError._PARTITION_EOF))
    with pytest.raises(KafkaException):
        provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            max_message_bytes=8388608,
            min_insync_replicas=1,
            admin_factory=lambda _: admin,
        )
