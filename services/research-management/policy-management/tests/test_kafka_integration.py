# pyright: reportUnknownArgumentType=false
# pyright: reportUnknownLambdaType=false
# pyright: reportUnknownMemberType=false
# pyright: reportUnknownParameterType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from confluent_kafka import Consumer, Producer

from policy_management.contracts import event
from policy_management.domain import PolicyDraft, sha256
from policy_management.repository import ConflictError, Repository

DATABASE_URL = os.environ.get("AELEV_PMS_TEST_DATABASE_URL")
BOOTSTRAP_SERVERS = os.environ.get("AELEV_PMS_TEST_KAFKA_BOOTSTRAP_SERVERS")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL or not BOOTSTRAP_SERVERS,
    reason="PMS PostgreSQL and Kafka integration endpoints are required",
)


def _publish(topic: str, key: str, raw: bytes) -> None:
    assert BOOTSTRAP_SERVERS is not None
    outcomes: list[object | None] = []
    producer = Producer(
        {
            "bootstrap.servers": BOOTSTRAP_SERVERS,
            "enable.idempotence": True,
            "acks": "all",
        }
    )
    producer.produce(
        topic,
        key=key.encode(),
        value=raw,
        on_delivery=lambda error, _message: outcomes.append(error),
    )
    assert producer.flush(15) == 0
    assert outcomes == [None]


def _consumer(group: str, topic: str) -> Consumer:
    assert BOOTSTRAP_SERVERS is not None
    consumer = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP_SERVERS,
            "group.id": group,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
        }
    )
    consumer.subscribe([topic])
    return consumer


def _next(consumer: Consumer, *, timeout: float = 20) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = consumer.poll(0.5)
        if message is None:
            continue
        assert message.error() is None
        return message
    raise AssertionError("Kafka message was not received before the deadline")


def _translation_source_text(
    item: tuple[dict[str, object], dict[str, Any]],
) -> str:
    return str(cast(dict[str, Any], item[1]["data"])["text"])


def _next_request(consumer: Consumer, request_id: str) -> Any:
    while True:
        message = _next(consumer)
        payload = cast(dict[str, Any], json.loads(message.value()))
        data = cast(dict[str, Any], payload["data"])
        if data["request_id"] == request_id:
            return message
        consumer.commit(message=message, asynchronous=False)


def test_priority_translation_survives_consumer_and_outbox_replay() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Kafka lifecycle",
                    "description": "Kafka replay path",
                    "source_language": "en",
                    "positive_terms": ["climate observatory"],
                    "negative_terms": ["public issuer"],
                    "target_actions": ["read a research report"],
                },
            }
        ),
        actor="integration-test",
    )
    repository.activate(cast(int, draft["version"]), actor="integration-test")
    localization_request_id = str(uuid.uuid4())
    repository.request_localization(
        request_id=localization_request_id,
        request_digest=sha256(localization_request_id.encode()),
        target_language="de",
        requested_by="integration-test",
        causation_id=localization_request_id,
    )

    requests: dict[str, tuple[dict[str, object], dict[str, Any]]] = {}
    for row in repository.pending_outbox():
        payload = cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))
        if (
            row["topic"] == "translation.requests.priority.v2"
            and payload["causationid"] == localization_request_id
        ):
            data = cast(dict[str, Any], payload["data"])
            requests[str(data["request_id"])] = (row, payload)
            _publish(
                str(row["topic"]),
                str(row["partition_key"]),
                cast(bytes, row["payload"]),
            )
            repository.mark_published(str(row["event_id"]), str(row["payload_digest"]))
    assert len(requests) == 5

    request_consumer = _consumer(
        "pms-priority-observer-" + uuid.uuid4().hex,
        "translation.requests.priority.v2",
    )
    observed: set[str] = set()
    try:
        while observed != set(requests):
            message = _next(request_consumer)
            payload = cast(dict[str, Any], json.loads(message.value()))
            request_id = str(cast(dict[str, Any], payload["data"])["request_id"])
            if request_id in requests:
                observed.add(request_id)
            request_consumer.commit(message=message, asynchronous=False)
    finally:
        request_consumer.close()

    ordered = sorted(requests.values(), key=_translation_source_text)
    for index, (row, request) in enumerate(ordered):
        data = cast(dict[str, Any], request["data"])
        raw, _ = event(
            "TranslationCompletedV2",
            event_id=str(uuid.uuid4()),
            subject="translation/" + str(data["request_id"]),
            correlation_id=str(request["correlationid"]),
            causation_id=str(data["request_id"]),
            producer="translator-service",
            owner_context="TRANSLATOR_SERVICE",
            data={
                "recorded_at": datetime.now(UTC).isoformat(),
                "request_id": data["request_id"],
                "request_digest": row["payload_digest"],
                "source_language": "en",
                "target_language": "de",
                "source_digest": data["source_digest"],
                "status": "SUCCEEDED",
                "translated_text": "de:" + str(data["text"]),
                "warnings": [],
                "error_code": "",
            },
        )
        _publish("translation.results.v2", str(data["request_id"]), raw)
        if index == 0:
            break

    result_group = "pms-result-replay-" + uuid.uuid4().hex
    first_consumer = _consumer(result_group, "translation.results.v2")
    first_request_id = str(cast(dict[str, Any], ordered[0][1]["data"])["request_id"])
    first_message = _next_request(first_consumer, first_request_id)
    first_raw = bytes(first_message.value())
    repository.accept_translation_result(
        first_raw,
        topic=first_message.topic(),
        partition=first_message.partition(),
        offset=first_message.offset(),
    )
    first_consumer.close()

    replay_consumer = _consumer(result_group, "translation.results.v2")
    replay = _next_request(replay_consumer, first_request_id)
    assert bytes(replay.value()) == first_raw
    repository.accept_translation_result(
        bytes(replay.value()),
        topic=replay.topic(),
        partition=replay.partition(),
        offset=replay.offset(),
    )
    replay_consumer.commit(message=replay, asynchronous=False)
    replay_consumer.close()
    partial = repository.localizations()[0]
    assert partial["state"] == "PENDING"
    assert partial["completed_lines"] == 1

    conflicting = cast(dict[str, Any], json.loads(first_raw))
    conflicting["data"]["translated_text"] = "different bytes"
    conflicting_raw = json.dumps(
        conflicting, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    with pytest.raises(ConflictError, match="PMS_INBOX_EVENT_CONFLICT"):
        repository.accept_translation_result(
            conflicting_raw,
            topic="translation.results.v2",
            partition=0,
            offset=uuid.uuid4().int % 1_000_000_000,
        )

    for second_row, second_request in ordered[1:]:
        second_data = cast(dict[str, Any], second_request["data"])
        second_raw, _ = event(
            "TranslationCompletedV2",
            event_id=str(uuid.uuid4()),
            subject="translation/" + str(second_data["request_id"]),
            correlation_id=str(second_request["correlationid"]),
            causation_id=str(second_data["request_id"]),
            producer="translator-service",
            owner_context="TRANSLATOR_SERVICE",
            data={
                "recorded_at": datetime.now(UTC).isoformat(),
                "request_id": second_data["request_id"],
                "request_digest": second_row["payload_digest"],
                "source_language": "en",
                "target_language": "de",
                "source_digest": second_data["source_digest"],
                "status": "SUCCEEDED",
                "translated_text": "de:" + str(second_data["text"]),
                "warnings": [],
                "error_code": "",
            },
        )
        _publish("translation.results.v2", str(second_data["request_id"]), second_raw)
        final_consumer = _consumer(result_group, "translation.results.v2")
        final_message = _next_request(final_consumer, str(second_data["request_id"]))
        repository.accept_translation_result(
            bytes(final_message.value()),
            topic=final_message.topic(),
            partition=final_message.partition(),
            offset=final_message.offset(),
        )
        final_consumer.commit(message=final_message, asynchronous=False)
        final_consumer.close()

    complete = repository.localizations()[0]
    assert complete["state"] == "READY"
    assert complete["completed_lines"] == 5
    localization_results = [
        row
        for row in repository.pending_outbox()
        if row["topic"] == "policy.localization-results.v4"
        and cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))[
            "correlationid"
        ]
        == localization_request_id
    ]
    assert len(localization_results) == 1
    result = localization_results[0]
    result_payload = cast(bytes, result["payload"])
    _publish(str(result["topic"]), str(result["partition_key"]), result_payload)
    _publish(str(result["topic"]), str(result["partition_key"]), result_payload)
    downstream = _consumer(
        "pms-localization-observer-" + uuid.uuid4().hex,
        "policy.localization-results.v4",
    )
    try:
        matching = []
        while len(matching) < 2:
            message = _next(downstream)
            payload = cast(dict[str, Any], json.loads(message.value()))
            if payload["correlationid"] == localization_request_id:
                matching.append(message)
        first, second = matching
        assert bytes(first.value()) == bytes(second.value()) == result_payload
    finally:
        downstream.close()
