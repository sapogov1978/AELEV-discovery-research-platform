from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

from zone_ingestion.kafka_topics import OWNED_TOPICS, KafkaTopicInspector


class _Future:
    def __init__(self, value: object) -> None:
        self._value = value

    def result(self, timeout: int) -> object:
        assert timeout == 10
        return self._value


class _Admin:
    def list_topics(self, timeout: int) -> object:
        assert timeout == 10
        return SimpleNamespace(
            topics={
                name: SimpleNamespace(
                    error=None,
                    partitions={0: SimpleNamespace(leader=1, replicas=[1], isrs=[1])},
                )
                for name in OWNED_TOPICS
            }
        )

    def describe_configs(self, resources: list[Any]) -> dict[Any, _Future]:
        return {
            resource: _Future(
                {
                    "cleanup.policy": SimpleNamespace(value="delete"),
                    "retention.ms": SimpleNamespace(value="-1"),
                    "unrelated": SimpleNamespace(value="hidden"),
                }
            )
            for resource in resources
        }


class _Message:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = json.dumps(payload).encode()

    def error(self) -> None:
        return None

    def partition(self) -> int:
        return 0

    def offset(self) -> int:
        return 1

    def timestamp(self) -> tuple[int, int]:
        return 1, 1_791_918_340_000

    def key(self) -> bytes:
        return b"gov"

    def value(self) -> bytes:
        return self._payload


class _Consumer:
    def __init__(self, messages: list[_Message] | None = None) -> None:
        self.messages = list(messages or [])
        self.assigned: list[Any] = []
        self.closed = False

    def list_topics(self, topic: str, timeout: int) -> object:
        assert topic in OWNED_TOPICS
        assert timeout == 10
        return SimpleNamespace(
            topics={topic: SimpleNamespace(error=None, partitions={0: object()})}
        )

    def get_watermark_offsets(
        self, partition: Any, *, timeout: int, cached: bool
    ) -> tuple[int, int]:
        assert timeout == 10
        assert cached is False
        return (0, 2) if partition.topic == OWNED_TOPICS[0] else (0, 0)

    def assign(self, partitions: list[Any]) -> None:
        self.assigned = partitions

    def poll(self, timeout: float) -> _Message | None:
        assert timeout == 0.5
        return self.messages.pop(0) if self.messages else None

    def close(self) -> None:
        self.closed = True


def test_topic_listing_is_limited_to_owner_declaration_and_physical_state() -> None:
    configurations: list[dict[str, object]] = []

    def consumer_factory(configuration: dict[str, object]) -> _Consumer:
        configurations.append(configuration)
        return _Consumer()

    inspector = KafkaTopicInspector(
        {"bootstrap.servers": "kafka:9092"},
        admin_factory=lambda _configuration: _Admin(),
        consumer_factory=consumer_factory,
    )

    result = inspector.topics()

    topics = cast(list[dict[str, Any]], result["topics"])
    assert [topic["name"] for topic in topics] == list(OWNED_TOPICS)
    assert topics[0]["message_count"] == 2
    assert topics[0]["configuration"] == {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
    }
    assert configurations[0]["enable.auto.commit"] is False
    assert configurations[0]["isolation.level"] == "read_committed"


def test_message_read_returns_summary_and_never_commits_an_offset() -> None:
    message = _Message(
        {
            "id": "event-1",
            "type": "com.aelev.domain-delegation-delta-batch.v1",
            "source": "urn:aelev:zone-ingestion",
            "subject": "gov",
            "time": "2026-10-13T14:28:50Z",
            "data": {
                "revision_id": "revision-1",
                "batch_index": 1,
                "is_last_batch": True,
                "changes": [
                    {"domain_name": "one.gov", "operation": "ADDED"},
                    {"domain_name": "two.gov", "operation": "REMOVED"},
                ],
            },
        }
    )
    consumer = _Consumer([message])
    inspector = KafkaTopicInspector(
        {"bootstrap.servers": "kafka:9092"},
        consumer_factory=lambda _configuration: consumer,
    )

    result = inspector.messages(
        OWNED_TOPICS[0],
        partition=0,
        offset=None,
        limit=1,
        include_payload=False,
    )

    items = cast(list[dict[str, Any]], result["messages"])
    item = items[0]
    assert item["event"]["data"] == {
        "revision_id": "revision-1",
        "batch_index": 1,
        "is_last_batch": True,
        "change_count": 2,
        "operations": {"ADDED": 1, "REMOVED": 1},
    }
    assert "payload" not in item
    assert consumer.assigned[0].offset == 1
    assert consumer.closed is True
