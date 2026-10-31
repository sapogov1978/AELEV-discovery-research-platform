"""Unavailable input is not an acknowledgement or a reason to recreate topics."""

from __future__ import annotations

from typing import cast
from unittest.mock import Mock

import pytest
from confluent_kafka import KafkaError, KafkaException

from zone_ingestion import temporary_zone_consumer as module
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.temporary_zone_consumer import TemporaryZoneFileProcessor


def consumer(
    monkeypatch: pytest.MonkeyPatch, error: KafkaError | None
) -> tuple[module.TemporaryZoneFileConsumer, Mock, Mock, Mock]:
    broker, processor, repository = Mock(), Mock(), Mock()
    broker.poll.return_value = Mock(error=Mock(return_value=error))
    monkeypatch.setattr(module, "Consumer", Mock(return_value=broker))
    result = module.TemporaryZoneFileConsumer(
        {},
        "test-only",
        cast(TemporaryZoneFileProcessor, processor),
        cast(ZoneRepository, repository),
        max_event_bytes=1024,
    )
    return result, broker, processor, repository


@pytest.mark.parametrize(
    "code",
    [
        KafkaError._PARTITION_EOF,
        KafkaError.UNKNOWN_TOPIC_OR_PART,
        KafkaError._UNKNOWN_TOPIC,
    ],
)
def test_absent_input_never_commits_or_creates_domain_work(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    value, broker, processor, repository = consumer(monkeypatch, KafkaError(code))
    assert value.run_once(0.1) is False
    broker.commit.assert_not_called()
    processor.accept.assert_not_called()
    repository.quarantine_temporary_zone_file.assert_not_called()


def test_retriable_error_is_not_a_failed_domain_submission(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    error = Mock(spec=KafkaError)
    error.code.return_value = KafkaError._TRANSPORT
    error.retriable.return_value = True
    value, broker, processor, repository = consumer(
        monkeypatch, cast(KafkaError, error)
    )
    assert value.run_once(0.1) is False
    assert value.run_once(0.1) is False
    assert (
        sum(r.message == "temporary_zone_input_unavailable" for r in caplog.records)
        == 1
    )
    broker.commit.assert_not_called()
    processor.accept.assert_not_called()
    repository.quarantine_temporary_zone_file.assert_not_called()


def test_authorization_error_does_not_get_silently_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value, broker, processor, _repository = consumer(
        monkeypatch, KafkaError(KafkaError.TOPIC_AUTHORIZATION_FAILED)
    )
    with pytest.raises(KafkaException):
        value.run_once(0.1)
    broker.commit.assert_not_called()
    processor.accept.assert_not_called()
