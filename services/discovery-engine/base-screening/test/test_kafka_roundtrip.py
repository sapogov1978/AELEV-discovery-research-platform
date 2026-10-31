# pyright: reportPrivateUsage=false
from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from threading import Event, Timer
from typing import cast

import pytest
from confluent_kafka import Consumer, KafkaError, Message, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from sqlalchemy.exc import OperationalError

from base_screening.contracts import DeltaBatch, KafkaCoordinate
from base_screening.outbox import OutboxRecord
from base_screening.repository import Repository
from base_screening.runtime import _run_delta_consumer
from base_screening.transport import DeltaConsumer, OutboxPublisher

BOOTSTRAP = os.getenv("AELEV_TEST_KAFKA_BOOTSTRAP", "")
CONTRACT_ROOT = Path(__file__).resolve().parents[1] / "contracts"
INPUT_TOPIC = "discovery.domain-delegation-deltas.v1"
LIFECYCLE_TOPIC = "discovery.domain-delegation-lifecycle.v1"

pytestmark = pytest.mark.skipif(not BOOTSTRAP, reason="isolated Kafka is required")


class _KafkaRepository:
    def __init__(self) -> None:
        self.accepted: list[tuple[DeltaBatch, KafkaCoordinate]] = []
        self.quarantined: list[tuple[KafkaCoordinate, bytes, str]] = []
        self.pending: tuple[OutboxRecord, ...] = ()
        self.published: list[str] = []
        self.failed: list[tuple[str, str]] = []

    def accept(self, batch: DeltaBatch, coordinate: KafkaCoordinate) -> None:
        self.accepted.append((batch, coordinate))

    def quarantine(self, coordinate: KafkaCoordinate, raw: bytes, reason: str) -> None:
        self.quarantined.append((coordinate, raw, reason))

    def pending_outbox(self, limit: int) -> tuple[OutboxRecord, ...]:
        return self.pending[:limit]

    def mark_outbox_published(self, event_id: str) -> None:
        self.published.append(event_id)

    def mark_outbox_failed(self, event_id: str, error_code: str) -> None:
        self.failed.append((event_id, error_code))


def _create_topics(*topics: str) -> None:
    admin = AdminClient({"bootstrap.servers": BOOTSTRAP})
    futures = admin.create_topics(
        [NewTopic(topic, num_partitions=1, replication_factor=1) for topic in topics]
    )
    for future in futures.values():
        try:
            future.result(20)
        except Exception as error:
            if "TOPIC_ALREADY_EXISTS" not in str(error):
                raise


def _produce(topic: str, payload: bytes, *, key: bytes = b"test") -> None:
    failures: list[str] = []

    def delivered(error: KafkaError | None, _: Message) -> None:
        if error is not None:
            failures.append(str(error))

    producer = Producer({"bootstrap.servers": BOOTSTRAP})
    producer.produce(topic, key=key, value=payload, on_delivery=delivered)
    assert producer.flush(20) == 0
    assert failures == []


def _event(event_id: str) -> bytes:
    event = json.loads(
        (CONTRACT_ROOT / "examples/DomainDelegationDeltaBatch.json").read_text(
            encoding="utf-8"
        )
    )
    event["id"] = event_id
    event["data"].update(
        delta_batch_id=f"kafka-roundtrip:{event_id}",
        zone_name="gov",
        revision_id=f"revision:{event_id}",
        batch_index=0,
        is_last_batch=True,
        changes=[
            {
                "domain_name": "kafka-roundtrip.gov",
                "operation": "ADDED",
                "previous_nameservers": [],
                "nameservers": ["ns.example.gov"],
            }
        ],
    )
    event["data"].pop("previous_revision_id", None)
    event["data"].pop("previous_revision_digest", None)
    return json.dumps(event, separators=(",", ":")).encode()


def _run_until(
    consumer: DeltaConsumer, repository: _KafkaRepository, target: str
) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        consumer.run_once(cast(Repository, repository), 1.0)
        if any(batch.event_id == target for batch, _ in repository.accepted):
            return
        if repository.quarantined and target == "quarantine":
            return
    pytest.fail(f"Kafka record was not consumed: {target}")


def test_real_kafka_input_output_replay_and_wrong_version() -> None:
    output_topic = "base-screening-roundtrip-" + uuid.uuid4().hex
    _create_topics(INPUT_TOPIC, LIFECYCLE_TOPIC, output_topic)

    event_id = str(uuid.uuid4())
    group_id = "base-screening-roundtrip-" + uuid.uuid4().hex
    repository = _KafkaRepository()
    incoming = DeltaConsumer(BOOTSTRAP, group_id)
    try:
        _produce(INPUT_TOPIC, _event(event_id))
        _run_until(incoming, repository, event_id)
    finally:
        incoming.close()

    restarted = DeltaConsumer(BOOTSTRAP, group_id)
    try:
        assert restarted.run_once(cast(Repository, repository), 2.0) is False
        invalid = json.loads(_event(str(uuid.uuid4())))
        invalid["type"] = "com.aelev.domain-delegation-delta-batch.v2"
        _produce(INPUT_TOPIC, json.dumps(invalid).encode())
        _run_until(restarted, repository, "quarantine")
    finally:
        restarted.close()

    assert [batch.event_id for batch, _ in repository.accepted].count(event_id) == 1
    assert repository.quarantined[-1][2] == "UNEXPECTED_EVENT_TYPE"

    payload = json.dumps({"event": "roundtrip", "id": event_id}).encode()
    outbox_id = str(uuid.uuid4())
    repository.pending = (
        OutboxRecord(outbox_id, output_topic, "kafka-roundtrip.gov", payload),
    )
    observer = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP,
            "group.id": "base-screening-output-" + uuid.uuid4().hex,
            "auto.offset.reset": "earliest",
        }
    )
    observer.subscribe([output_topic])
    outgoing = OutboxPublisher(BOOTSTRAP)
    try:
        assert outgoing.run_once(cast(Repository, repository)) == 1
        deadline = time.monotonic() + 20
        observed: bytes | None = None
        while time.monotonic() < deadline and observed is None:
            message = observer.poll(1.0)
            if message is not None and message.error() is None:
                observed = message.value()
        assert observed == payload
    finally:
        outgoing.close()
        observer.close()
    assert repository.published == [outbox_id]
    assert repository.failed == []


@pytest.mark.parametrize("after_sql_commit", [False, True])
def test_real_consumer_sql_retry_replays_exact_record_and_commits_next(
    after_sql_commit: bool,
) -> None:
    """Real broker positions; SQL outage/ambiguous commit is injected explicitly."""
    _create_topics(INPUT_TOPIC, LIFECYCLE_TOPIC)
    first_id, following_id = str(uuid.uuid4()), str(uuid.uuid4())
    group = "base-screening-storage-retry-" + uuid.uuid4().hex
    _produce(INPUT_TOPIC, _event(first_id))
    _produce(INPUT_TOPIC, _event(following_id))
    stop = Event()
    attempts: list[KafkaCoordinate] = []
    effects: set[str] = set()

    class ProcessControl:
        def run(self, role: str, work: Callable[[], bool]) -> bool:
            assert role == "delta-consumer"
            return work()

    class RetryRepository(_KafkaRepository):
        def __init__(self) -> None:
            super().__init__()
            self.processes = ProcessControl()

        def verify_schema(self) -> None:
            return None

        def accept(self, batch: DeltaBatch, coordinate: KafkaCoordinate) -> None:
            if batch.event_id == first_id:
                attempts.append(coordinate)
                if len(attempts) == 1:
                    if after_sql_commit:
                        effects.add(batch.event_id)
                    raise OperationalError("injected SQL outage", {}, Exception())
            effects.add(batch.event_id)
            if batch.event_id == following_id:
                stop.set()

    repository = RetryRepository()
    timer = Timer(90, stop.set)
    timer.start()
    try:
        _run_delta_consumer(
            lambda: DeltaConsumer(BOOTSTRAP, group),
            repository=cast(Repository, repository),
            run_once=False,
            stop=stop,
        )
    finally:
        timer.cancel()
        timer.join()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert first_id in effects and following_id in effects
    observer = Consumer(
        {"bootstrap.servers": BOOTSTRAP, "group.id": group, "enable.auto.commit": False}
    )
    try:
        committed = observer.committed(
            [TopicPartition(INPUT_TOPIC, attempts[0].partition)], timeout=10
        )
        assert committed[0].offset == attempts[0].offset + 2
    finally:
        observer.close()
