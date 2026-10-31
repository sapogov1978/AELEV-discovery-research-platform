"""Read-only operator inspection of Kafka topics owned by Zone Ingestion."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import AdminClient, ConfigResource


@dataclass(frozen=True, slots=True)
class TopicDeclaration:
    name: str
    event_type: str
    purpose: str


OWNED_TOPIC_DECLARATIONS = (
    TopicDeclaration(
        name="discovery.domain-delegation-deltas.v1",
        event_type="com.aelev.domain-delegation-delta-batch.v1",
        purpose="Изменения между последовательными ревизиями zone file.",
    ),
    TopicDeclaration(
        name="discovery.domain-delegation-lifecycle.v1",
        event_type="com.aelev.domain-delegation-lifecycle-changed.v1",
        purpose="Переходы REMOVED и REINTRODUCED с поколением делегации.",
    ),
    TopicDeclaration(
        name="discovery.domain-delegation-snapshots.v1",
        event_type="com.aelev.domain-delegation-snapshot.v1",
        purpose="Полные восстановительные снимки авторитетных делегаций.",
    ),
)
OWNED_TOPICS = tuple(item.name for item in OWNED_TOPIC_DECLARATIONS)
_DECLARATIONS = {item.name: item for item in OWNED_TOPIC_DECLARATIONS}
_VISIBLE_CONFIG = (
    "cleanup.policy",
    "retention.ms",
    "retention.bytes",
    "max.message.bytes",
    "min.insync.replicas",
)
_PARTITION_EOF_CODE = -191


class TopicInspectionError(RuntimeError):
    """Kafka could not provide a bounded owner-topic inspection."""


class TopicInspector(Protocol):
    def topics(self) -> dict[str, object]: ...

    def messages(
        self,
        topic_name: str,
        *,
        partition: int,
        offset: int | None,
        limit: int,
        include_payload: bool,
    ) -> dict[str, object]: ...


class KafkaTopicInspector:
    """Inspect exact owner topics without joining a group or committing offsets."""

    def __init__(
        self,
        configuration: Mapping[str, object],
        *,
        admin_factory: Callable[[dict[str, object]], Any] = AdminClient,
        consumer_factory: Callable[[dict[str, object]], Any] = Consumer,
    ) -> None:
        self._configuration = dict(configuration)
        self._admin_factory = admin_factory
        self._consumer_factory = consumer_factory

    def topics(self) -> dict[str, object]:
        try:
            admin = self._admin_factory(self._configuration)
            metadata = admin.list_topics(timeout=10)
            resources = [
                ConfigResource(ConfigResource.Type.TOPIC, name) for name in OWNED_TOPICS
            ]
            described = {
                resource.name: future.result(timeout=10)
                for resource, future in admin.describe_configs(resources).items()
            }
            consumer = self._consumer()
            try:
                items = [
                    self._topic_view(metadata, described, consumer, declaration)
                    for declaration in OWNED_TOPIC_DECLARATIONS
                ]
            finally:
                consumer.close()
        except TopicInspectionError:
            raise
        except Exception as error:
            raise TopicInspectionError(
                "Kafka topic inspection is unavailable"
            ) from error
        return {
            "owner": "ZONE_INGESTION",
            "topics": items,
            "observed_at": datetime.now(UTC).isoformat(),
        }

    def messages(
        self,
        topic_name: str,
        *,
        partition: int,
        offset: int | None,
        limit: int,
        include_payload: bool,
    ) -> dict[str, object]:
        declaration = _DECLARATIONS.get(topic_name)
        if declaration is None:
            raise KeyError(topic_name)
        if include_payload and limit != 1:
            raise ValueError("full payload requires limit=1")
        consumer = self._consumer()
        try:
            metadata = consumer.list_topics(topic=topic_name, timeout=10)
            topic = metadata.topics.get(topic_name)
            if topic is None or getattr(topic, "error", None) is not None:
                raise TopicInspectionError("Kafka topic inspection is unavailable")
            if partition not in topic.partitions:
                raise IndexError(partition)
            low, high = consumer.get_watermark_offsets(
                TopicPartition(topic_name, partition), timeout=10, cached=False
            )
            start = max(low, high - limit) if offset is None else offset
            if start < low:
                raise ValueError(f"offset must be at least the low watermark {low}")
            if start > high:
                raise ValueError(f"offset must not exceed the high watermark {high}")
            items = self._read(
                consumer,
                topic_name=topic_name,
                partition=partition,
                start=start,
                high=high,
                limit=limit,
                include_payload=include_payload,
            )
        except (IndexError, KeyError, ValueError):
            raise
        except TopicInspectionError:
            raise
        except Exception as error:
            raise TopicInspectionError(
                "Kafka topic inspection is unavailable"
            ) from error
        finally:
            consumer.close()
        return {
            "topic": topic_name,
            "event_type": declaration.event_type,
            "partition": partition,
            "low_watermark": low,
            "high_watermark": high,
            "requested_offset": start,
            "next_offset": cast(int, items[-1]["offset"]) + 1 if items else start,
            "messages": items,
            "observed_at": datetime.now(UTC).isoformat(),
        }

    def _consumer(self) -> Any:
        return self._consumer_factory(
            {
                **self._configuration,
                "client.id": "zone-ingestion-topic-inspector",
                "group.id": "zone-ingestion-topic-inspector",
                "enable.auto.commit": False,
                "enable.auto.offset.store": False,
                "allow.auto.create.topics": False,
                "isolation.level": "read_committed",
                "enable.partition.eof": True,
            }
        )

    def _topic_view(
        self,
        metadata: Any,
        described: Mapping[str, Any],
        consumer: Any,
        declaration: TopicDeclaration,
    ) -> dict[str, object]:
        topic = metadata.topics.get(declaration.name)
        if topic is None or getattr(topic, "error", None) is not None:
            return {
                "name": declaration.name,
                "event_type": declaration.event_type,
                "purpose": declaration.purpose,
                "available": False,
                "partition_count": 0,
                "replication_factor": 0,
                "partitions": [],
                "message_count": 0,
                "configuration": {},
            }
        partitions: list[dict[str, object]] = []
        total = 0
        for number, item in sorted(topic.partitions.items()):
            low, high = consumer.get_watermark_offsets(
                TopicPartition(declaration.name, number), timeout=10, cached=False
            )
            count = max(0, high - low)
            total += count
            partitions.append(
                {
                    "partition": number,
                    "leader": item.leader,
                    "replicas": list(item.replicas),
                    "in_sync_replicas": list(item.isrs),
                    "low_watermark": low,
                    "high_watermark": high,
                    "message_count": count,
                }
            )
        configuration = {
            key: entry.value
            for key, entry in described[declaration.name].items()
            if key in _VISIBLE_CONFIG
        }
        replication = (
            len(next(iter(topic.partitions.values())).replicas)
            if topic.partitions
            else 0
        )
        return {
            "name": declaration.name,
            "event_type": declaration.event_type,
            "purpose": declaration.purpose,
            "available": True,
            "partition_count": len(topic.partitions),
            "replication_factor": replication,
            "message_count": total,
            "configuration": configuration,
            "partitions": partitions,
        }

    def _read(
        self,
        consumer: Any,
        *,
        topic_name: str,
        partition: int,
        start: int,
        high: int,
        limit: int,
        include_payload: bool,
    ) -> list[dict[str, object]]:
        if start == high:
            return []
        consumer.assign([TopicPartition(topic_name, partition, start)])
        items: list[dict[str, object]] = []
        deadline = datetime.now(UTC).timestamp() + 10
        while len(items) < limit and datetime.now(UTC).timestamp() < deadline:
            message = consumer.poll(timeout=0.5)
            if message is None:
                continue
            error = message.error()
            if error is not None:
                if error.code() == _PARTITION_EOF_CODE:
                    break
                raise TopicInspectionError("Kafka message read failed")
            if message.offset() >= high:
                break
            items.append(self._message_view(message, include_payload=include_payload))
        return items

    @staticmethod
    def _message_view(message: Any, *, include_payload: bool) -> dict[str, object]:
        raw = message.value()
        if not isinstance(raw, bytes):
            raise TopicInspectionError("Kafka message has no byte payload")
        try:
            decoded: object = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TopicInspectionError("Kafka message is not valid JSON") from error
        if not isinstance(decoded, dict):
            raise TopicInspectionError("Kafka message is not a JSON object")
        payload = cast(dict[str, object], decoded)
        timestamp_type, timestamp_ms = message.timestamp()
        timestamp = (
            datetime.fromtimestamp(timestamp_ms / 1000, UTC).isoformat()
            if timestamp_ms is not None and timestamp_ms >= 0
            else None
        )
        key = message.key()
        result: dict[str, object] = {
            "partition": message.partition(),
            "offset": message.offset(),
            "timestamp_type": timestamp_type,
            "timestamp": timestamp,
            "key": key.decode("utf-8", errors="replace") if key else None,
            "size_bytes": len(raw),
            "event": _event_summary(payload),
        }
        if include_payload:
            result["payload"] = payload
        return result


def _event_summary(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise TopicInspectionError("Kafka message is not a JSON object")
    event = cast(dict[str, object], payload)
    raw_data = event.get("data")
    data = cast(dict[str, object], raw_data) if isinstance(raw_data, dict) else {}
    summary: dict[str, object] = {
        "id": event.get("id"),
        "type": event.get("type"),
        "source": event.get("source"),
        "subject": event.get("subject"),
        "time": event.get("time"),
    }
    event_type = event.get("type")
    if event_type == "com.aelev.domain-delegation-delta-batch.v1":
        changes = data.get("changes")
        operations = Counter[str]()
        change_count: int | None = None
        if isinstance(changes, list):
            change_items = cast(list[object], changes)
            change_count = len(change_items)
            operations.update(
                operation
                for item in change_items
                if isinstance(item, dict)
                and isinstance(
                    (operation := cast(dict[str, object], item).get("operation")),
                    str,
                )
            )
        summary["data"] = {
            "revision_id": data.get("revision_id"),
            "batch_index": data.get("batch_index"),
            "is_last_batch": data.get("is_last_batch"),
            "change_count": change_count,
            "operations": dict(sorted(operations.items())),
        }
    elif event_type == "com.aelev.domain-delegation-lifecycle-changed.v1":
        summary["data"] = {
            key: data.get(key)
            for key in (
                "domain_name",
                "zone_name",
                "delegation_generation",
                "state",
                "operation",
                "zone_revision_id",
            )
        }
    elif event_type == "com.aelev.domain-delegation-snapshot.v1":
        records = data.get("records")
        record_count = (
            len(cast(list[object], records)) if isinstance(records, list) else None
        )
        summary["data"] = {
            "snapshot_id": data.get("snapshot_id"),
            "zone_name": data.get("zone_name"),
            "revision_id": data.get("revision_id"),
            "batch_index": data.get("batch_index"),
            "is_last_batch": data.get("is_last_batch"),
            "record_count": record_count,
        }
    else:
        summary["data"] = {"keys": sorted(data)}
    return summary
