"""Real Kafka/SQL crash replay; no operational broker, database or model."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest
from aelev_delivery.journal import DeliveryJournal
from confluent_kafka import (
    Consumer,
    KafkaError,
    KafkaException,
    Producer,
    TopicPartition,
)
from confluent_kafka.admin import AdminClient, NewTopic
from runtime_fixtures import command, context
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from advance_screening.delivery import resolve_recipients
from advance_screening.events import COMMAND_TOPIC, LIFECYCLE_TOPIC, digest
from advance_screening.handoff import PUBLICATION_TOPICS, outgoing
from advance_screening.model_input import model_request
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.transport import Intake, Outbox
from alembic import command as migration
from alembic.config import Config

CLUSTER = "QVNDUmVhZHlUZXN0MDAwMQ"


@pytest.fixture(scope="module")
def broker() -> dict[str, Any]:
    address = os.environ.get("AELEV_ASC_TEST_KAFKA_BOOTSTRAP")
    if not address:
        pytest.skip("requires the isolated readiness Kafka")
    configuration = {"bootstrap.servers": address}
    admin = AdminClient(configuration)
    metadata = admin.list_topics(timeout=20)
    assert metadata.cluster_id == CLUSTER, "REFUSING_NON_READINESS_KAFKA"
    topics = [
        NewTopic(name, num_partitions=1, replication_factor=1)
        for name in (COMMAND_TOPIC, LIFECYCLE_TOPIC, *sorted(PUBLICATION_TOPICS))
        if name not in metadata.topics
    ]
    futures = admin.create_topics(topics) if topics else {}
    for future in futures.values():
        future.result(20)
    return configuration


@pytest.fixture
def replay_repository(
    broker: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Iterator[Repository]:
    # Schemas stay in the disposable tmpfs database for the subsequent pg_dump
    # verification. The dedicated Compose owns all data and has no host ports.
    url = os.environ["AELEV_ASC_TEST_DATABASE_URL"]
    admin = create_engine(url)
    schema = "asc_replay_" + uuid.uuid4().hex
    monkeypatch.setenv("AELEV_ASC_TEST_KAFKA_GROUP", schema)
    with admin.begin() as connection:
        assert (
            connection.execute(text("SELECT current_database()")).scalar_one()
            == "test_ass"
        )
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    repository = Repository(url.render_as_string(hide_password=False), mode="SERVICE")
    with repository.engine.begin() as connection:
        cfg = Config()
        cfg.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        cfg.attributes["connection"] = connection
        migration.upgrade(cfg, "head")
    try:
        yield repository
    finally:
        repository.close()
        admin.dispose()


def child(repository: Repository, phase: str) -> None:
    env = {
        **os.environ,
        "AELEV_ASC_TEST_DATABASE_URL": repository.engine.url.render_as_string(
            hide_password=False
        ),
    }
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("readiness_crash.py")), phase],
        env=env,
        timeout=50,
        capture_output=True,
    )
    assert (
        result.returncode == {"input": 71, "output": 72}[phase]
    ), "CRASH_BOUNDARY_NOT_REACHED"


def consume(observer: Consumer, expected: int) -> list[bytes]:
    deadline = time.monotonic() + 30
    values: list[bytes] = []
    while len(values) < expected and time.monotonic() < deadline:
        message = observer.poll(0.2)
        if message is not None and message.error() is None:
            value = message.value()
            assert isinstance(value, bytes)
            values.append(value)
    assert len(values) == expected
    return values


def initial_offset(bootstrap: Consumer, offset: int) -> None:
    """Metadata readiness does not imply readiness of a cold group coordinator."""
    deadline = time.monotonic() + 30
    while True:
        try:
            bootstrap.commit(
                offsets=[TopicPartition(COMMAND_TOPIC, 0, offset)], asynchronous=False
            )
            return
        except KafkaException as exception:
            error = exception.args[0]
            if (
                not isinstance(error, KafkaError)
                or error.code()
                not in {
                    KafkaError.NOT_COORDINATOR,
                    KafkaError.COORDINATOR_NOT_AVAILABLE,
                    KafkaError.COORDINATOR_LOAD_IN_PROGRESS,
                }
                or time.monotonic() >= deadline
            ):
                raise
            bootstrap.poll(0.2)


def test_initial_offset_retries_only_temporary_coordinator_errors() -> None:
    bootstrap = Mock(spec=Consumer)
    error = Mock(spec=KafkaError)
    error.code.return_value = KafkaError.NOT_COORDINATOR
    bootstrap.commit.side_effect = [KafkaException(error), None]
    initial_offset(cast(Consumer, bootstrap), 7)
    assert bootstrap.commit.call_count == 2
    bootstrap.poll.assert_called_once_with(0.2)


def test_initial_offset_does_not_retry_other_failures() -> None:
    bootstrap = Mock(spec=Consumer)
    bootstrap.commit.side_effect = KafkaException("not a temporary coordinator error")
    with pytest.raises(KafkaException):
        initial_offset(cast(Consumer, bootstrap), 7)
    bootstrap.poll.assert_not_called()


def test_initial_offset_stops_at_deadline() -> None:
    bootstrap = Mock(spec=Consumer)
    error = Mock(spec=KafkaError)
    error.code.return_value = KafkaError.NOT_COORDINATOR
    bootstrap.commit.side_effect = KafkaException(error)
    with patch(__name__ + ".time") as clock:
        clock.monotonic.side_effect = [0, 31]
        with pytest.raises(KafkaException):
            initial_offset(cast(Consumer, bootstrap), 7)
    assert bootstrap.commit.call_count == 1
    bootstrap.poll.assert_not_called()


def test_real_commit_offset_and_broker_ack_crash_recovery(
    replay_repository: Repository, broker: dict[str, Any]
) -> None:
    repository = replay_repository
    group = os.environ["AELEV_ASC_TEST_KAFKA_GROUP"]
    bootstrap = Consumer({**broker, "group.id": group, "socket.timeout.ms": 5000})
    try:
        _, base_offset = bootstrap.get_watermark_offsets(
            TopicPartition(COMMAND_TOPIC, 0), timeout=15
        )
        initial_offset(bootstrap, base_offset)
    finally:
        bootstrap.close()
    raw = command("readiness-input", context())
    producer = Producer(broker)
    producer.produce(COMMAND_TOPIC, key="readiness", value=raw)
    assert producer.flush(15) == 0
    child(repository, "input")
    assert repository.jobs()["filtered_total"] == 1
    assert repository.details("readiness-input")["attempt"] == 0
    restarted = Intake(
        Queue(repository.engine), {**broker, "session.timeout.ms": 6000}, group_id=group
    )
    try:
        committed = restarted.consumer.committed(
            [TopicPartition(COMMAND_TOPIC, 0)], timeout=15
        )
        assert committed[0].offset == base_offset
        deadline = time.monotonic() + 30
        while not restarted.once():
            assert time.monotonic() < deadline
        committed = restarted.consumer.committed(
            [TopicPartition(COMMAND_TOPIC, 0)], timeout=15
        )
        assert committed[0].offset == base_offset + 1
    finally:
        restarted.close()
    assert repository.jobs()["filtered_total"] == 1
    queue = Queue(repository.engine)
    lease = queue.claim("readiness-worker")
    assert lease is not None
    result = {
        "documents": [{"request": model_request(context()), "response": None}],
        "model_ref": "readiness-software-fixture",
        "bundle_digest": digest(b"software-test-only"),
    }
    assert queue.complete(lease, "ACCEPT", result, outgoing(lease, "ACCEPT", result))
    with repository.engine.connect() as connection:
        original = bytes(
            connection.execute(text("SELECT payload FROM stage_outbox")).scalar_one()
        )
        topic = connection.execute(text("SELECT topic FROM stage_outbox")).scalar_one()
    observer = Consumer(
        {
            **broker,
            "group.id": "readiness-observer-" + uuid.uuid4().hex,
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
        }
    )
    _, output_start = observer.get_watermark_offsets(
        TopicPartition(topic, 0), timeout=15
    )
    observer.assign([TopicPartition(topic, 0, output_start)])
    journal = DeliveryJournal(
        repository.engine, repository.owner, resolve_recipients=resolve_recipients
    )
    publisher = Outbox(journal, broker)
    try:
        child(repository, "output")
        assert consume(observer, 1) == [original]
        assert repository.jobs()["handoffs"] == {"published_jobs": 0}
        assert publisher.once() == 1
        assert consume(observer, 1) == [original]
        assert publisher.once() == 0
        assert repository.jobs()["handoffs"] == {"published_jobs": 1}
        queue.accept(
            COMMAND_TOPIC, "", command("readiness-input", context(), action="CANCEL")
        )
        assert publisher.once() == 1
        with repository.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM stage_outbox")
                ).scalar_one()
                == 2
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM delivery_archive")
                ).scalar_one()
                == 0
            )
    finally:
        publisher.close()
        observer.close()
    assert repository.details("readiness-input")["state"] == "CANCELLED"
    assert repository.processing()["processing_requested"] is False
