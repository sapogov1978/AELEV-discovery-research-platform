"""Sustained real SQL/Kafka load, not a model speed or quality benchmark."""

from __future__ import annotations

import json
import os
import resource
import statistics
import time
from typing import Any

import pytest
from aelev_delivery.journal import DeliveryJournal
from confluent_kafka import Consumer, Producer, TopicPartition
from runtime_fixtures import command, context
from sqlalchemy import text
from test_kafka_recovery import broker as _broker_fixture
from test_kafka_recovery import replay_repository as _repository_fixture

from advance_screening.delivery import resolve_recipients
from advance_screening.events import COMMAND_TOPIC, LIFECYCLE_TOPIC, digest
from advance_screening.handoff import outgoing
from advance_screening.model_input import model_request
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.transport import Intake, Outbox

broker = _broker_fixture
replay_repository = _repository_fixture


def test_sustained_sql_kafka_and_operator_projections(
    replay_repository: Repository, broker: dict[str, Any]
) -> None:
    seconds = int(os.environ.get("AELEV_ASC_TEST_SOAK_SECONDS", "0"))
    if not seconds:
        pytest.skip("run separately with AELEV_ASC_TEST_SOAK_SECONDS=600")
    assert 60 <= seconds <= 1800
    repository = replay_repository
    group = os.environ["AELEV_ASC_TEST_KAFKA_GROUP"]
    bootstrap = Consumer({**broker, "group.id": group})
    try:
        metadata = bootstrap.list_topics(timeout=15)
        offsets: list[TopicPartition] = []
        for topic in (COMMAND_TOPIC, LIFECYCLE_TOPIC):
            for partition in metadata.topics[topic].partitions:
                _, high = bootstrap.get_watermark_offsets(
                    TopicPartition(topic, partition), timeout=15
                )
                offsets.append(TopicPartition(topic, partition, high))
        bootstrap.commit(offsets=offsets, asynchronous=False)
    finally:
        bootstrap.close()
    started = time.monotonic()
    samples: list[float] = []
    material = context(body="synthetic transport load document " * 120)
    raw = [command(f"soak-{index}", material) for index in range(1000)]
    producer = Producer(broker)
    for value in raw:
        producer.produce(COMMAND_TOPIC, key="software-soak", value=value)
    assert producer.flush(20) == 0
    queue = Queue(repository.engine)
    intake = Intake(queue, broker, group_id=group)
    consumed = 0
    try:
        while consumed < len(raw):
            consumed += bool(intake.once())
            assert time.monotonic() - started < 300, "SOAK_INTAKE_STALLED"
    finally:
        intake.close()
    assert repository.jobs()["filtered_total"] == 1000
    # Replay all exact inputs without creating more jobs or model labels.
    for value in raw:
        queue.accept(COMMAND_TOPIC, "", value)
    result = {
        "model_ref": "software-transport-only",
        "bundle_digest": digest(b"not-a-model-quality-release"),
        "documents": [{"request": model_request(material), "response": None}],
    }
    for index in range(1000):
        lease = queue.claim("software-soak")
        assert lease is not None
        outcome = ("ACCEPT", "REJECT", "REVIEW")[index % 3]
        assert queue.complete(lease, outcome, result, outgoing(lease, outcome, result))
    publisher = Outbox(
        DeliveryJournal(
            repository.engine, repository.owner, resolve_recipients=resolve_recipients
        ),
        broker,
    )
    published = 0
    while published < 334:
        published += publisher.once()
        assert time.monotonic() - started < 450, "SOAK_PUBLICATION_STALLED"
    before = repository.processes.overview()["processes"]
    while time.monotonic() - started < seconds:
        tick = time.monotonic()
        for selection, expected in (
            ("pending", 0),
            ("operator", 333),
            ("accepted", 334),
            ("rejected", 333),
        ):
            page = repository.jobs(selection=selection)
            assert page["filtered_total"] == expected
            assert page["handoffs"] == {"published_jobs": 334}
        samples.append(time.monotonic() - tick)
        time.sleep(0.1)
    assert repository.processes.overview()["processes"] == before
    with repository.engine.connect() as connection:
        counts = {
            str(row[0]): int(row[1])
            for row in connection.execute(
                text("SELECT outcome,count(*) FROM stage_job GROUP BY outcome")
            ).all()
        }
        assert counts == {"ACCEPT": 334, "REJECT": 333, "REVIEW": 333}
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_outbox WHERE published_at IS NOT NULL")
            ).scalar_one()
            == 334
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_operator_decision")
            ).scalar_one()
            == 0
        )
    assert samples, "SOAK_WORK_PHASE_EXCEEDED_DURATION"
    p95 = statistics.quantiles(samples, n=20)[18] if len(samples) > 1 else samples[0]
    assert p95 < 5
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert peak < 500 * 1024  # Linux KiB; the test runs in its bounded container.
    print(
        json.dumps(
            {
                "kind": "SQL_KAFKA_SOAK_NOT_MODEL_QUALITY",
                "jobs": 1000,
                "replayed_inputs": 1000,
                "published": published,
                "seconds": time.monotonic() - started,
                "projection_samples": len(samples),
                "projection_p95_seconds": p95,
                "peak_rss_kib": peak,
                "process_control_unchanged": True,
                "human_labels_created": 0,
            },
            sort_keys=True,
        )
    )
