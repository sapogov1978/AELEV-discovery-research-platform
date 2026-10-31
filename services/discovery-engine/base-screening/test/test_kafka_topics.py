from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from confluent_kafka.admin import ConfigResource

from base_screening.kafka_topics import OWNED_TOPIC, provision_owned_topics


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
        return self._result


class _Admin:
    def __init__(self, configuration: dict[str, object]) -> None:
        self.configuration = configuration
        self.topic: _Topic | None = None
        self.created: list[Any] = []
        self.values = {
            "cleanup.policy": "delete",
            "retention.ms": "-1",
            "retention.bytes": "-1",
            "max.message.bytes": "8388608",
            "min.insync.replicas": "1",
        }

    def list_topics(self, timeout: int) -> _Metadata:
        assert timeout == 15
        return _Metadata({} if self.topic is None else {OWNED_TOPIC: self.topic})

    def create_topics(self, topics: list[Any]) -> dict[str, _Future]:
        self.created.extend(topics)
        self.topic = _Topic({number: _Partition() for number in range(6)})
        return {OWNED_TOPIC: _Future()}

    def describe_configs(
        self, resources: list[ConfigResource]
    ) -> dict[ConfigResource, _Future]:
        return {
            resources[0]: _Future(
                {key: _ConfigEntry(value) for key, value in self.values.items()}
            )
        }


def test_provisioner_creates_and_verifies_only_owned_topic() -> None:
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

    assert len(admin.created) == 1
    assert admin.created[0].topic == OWNED_TOPIC


def test_provisioner_rejects_existing_configuration_drift() -> None:
    admin = _Admin({})
    admin.topic = _Topic({number: _Partition() for number in range(6)})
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
