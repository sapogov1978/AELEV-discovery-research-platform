# pyright: reportPrivateUsage=false
from __future__ import annotations

import json
from collections.abc import Callable
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as StorageTimeoutError

from base_screening.observability import JsonFormatter
from base_screening.outbox import OutboxRecord
from base_screening.runtime import _run_outbox_publisher, _transient_storage_error
from base_screening.transport import OutboxPublisher


class DriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        self.sqlstate = sqlstate
        super().__init__("private connection and query contents")


def storage_error(sqlstate: str) -> OperationalError:
    return OperationalError("private query", {}, DriverError(sqlstate))


@pytest.mark.parametrize(
    "sqlstate", ["08006", "40001", "40P01", "53300", "57014", "57P01", "57P02", "57P03"]
)
def test_only_transient_sqlstates_are_retried(sqlstate: str) -> None:
    assert _transient_storage_error(storage_error(sqlstate))


@pytest.mark.parametrize("sqlstate", ["28P01", "42501", "42P01", "23505", "XX000"])
def test_permanent_sqlstates_fail_closed(sqlstate: str) -> None:
    assert not _transient_storage_error(storage_error(sqlstate))


def test_driver_and_pool_connection_timeouts_are_transient() -> None:
    assert _transient_storage_error(OperationalError("", {}, Exception("timeout")))
    assert _transient_storage_error(InterfaceError("", {}, Exception("closed")))
    assert _transient_storage_error(StorageTimeoutError())
    assert not _transient_storage_error(ProgrammingError("", {}, Exception("schema")))


def test_outbox_recovers_without_changing_work_or_logging_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    repository.processes.run.side_effect = [
        storage_error("57014"),
        False,
        storage_error("08006"),
        True,
    ]
    stop.is_set.side_effect = [False] * 4 + [True]
    _run_outbox_publisher(publisher, repository=repository, run_once=False, stop=stop)
    assert [call.args[0] for call in stop.wait.call_args_list] == [1.0, 1.0, 1.0]
    assert all(
        call.args[0] == "outbox" for call in repository.processes.run.call_args_list
    )
    for call in repository.processes.run.call_args_list:
        call.args[1]()
    assert publisher.run_once.call_count == 4
    publisher.run_once.assert_called_with(repository)
    publisher.close.assert_called_once()
    assert "private" not in caplog.text
    record = next(r for r in caplog.records if r.message == "outbox_storage_retry")
    document = json.loads(JsonFormatter().format(record))
    assert document["reason_code"] == "STORAGE_STATEMENT_TIMEOUT"
    assert document["attempt_count"] == 1
    assert document["retry_seconds"] == 1
    assert "private" not in json.dumps(document)


def test_outbox_exhausts_five_delayed_retries(caplog: pytest.LogCaptureFixture) -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    error = storage_error("57014")
    repository.processes.run.side_effect = error
    stop.is_set.return_value = False
    with pytest.raises(OperationalError) as raised:
        _run_outbox_publisher(
            publisher, repository=repository, run_once=False, stop=stop
        )
    assert raised.value is error
    assert repository.processes.run.call_count == 6
    assert [call.args[0] for call in stop.wait.call_args_list] == [1, 2, 5, 10, 30]
    assert "outbox_storage_retry_exhausted" in caplog.text
    assert "private" not in caplog.text
    publisher.close.assert_called_once()


@pytest.mark.parametrize("run_once,sqlstate", [(True, "57014"), (False, "28P01")])
def test_single_run_and_permanent_errors_are_not_retried(
    run_once: bool, sqlstate: str
) -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    stop.is_set.return_value = False
    repository.processes.run.side_effect = storage_error(sqlstate)
    with pytest.raises(OperationalError):
        _run_outbox_publisher(
            publisher, repository=repository, run_once=run_once, stop=stop
        )
    stop.wait.assert_not_called()
    publisher.close.assert_called_once()


def test_stop_interrupts_retry_without_another_publication() -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    repository.processes.run.side_effect = storage_error("57014")
    stop.is_set.side_effect = [False, True]
    _run_outbox_publisher(publisher, repository=repository, run_once=False, stop=stop)
    repository.processes.run.assert_called_once()
    stop.wait.assert_called_once_with(1.0)
    publisher.close.assert_called_once()


def test_single_run_returns_after_one_publication() -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    stop.is_set.return_value = False
    _run_outbox_publisher(publisher, repository=repository, run_once=True, stop=stop)
    repository.processes.run.assert_called_once()
    stop.wait.assert_not_called()
    publisher.close.assert_called_once()


def test_retry_after_kafka_ack_preserves_event_identity_and_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    producer, repository, stop = Mock(), Mock(), Mock()
    monkeypatch.setattr(
        "base_screening.transport.Producer", Mock(return_value=producer)
    )
    event = OutboxRecord(
        "event-1", "owned-topic", "site-1", b"immutable original bytes"
    )
    repository.pending_outbox.return_value = (event,)

    def controlled_work(_role: str, work: Callable[[], int]) -> int:
        return work()

    def acknowledge(
        _topic: str,
        *,
        key: bytes,
        value: bytes,
        on_delivery: Callable[[object, object], None],
    ) -> None:
        on_delivery(None, Mock())

    repository.processes.run.side_effect = controlled_work
    repository.mark_outbox_published.side_effect = [storage_error("57014"), None]
    producer.produce.side_effect = acknowledge
    stop.is_set.side_effect = [False, False, True]
    _run_outbox_publisher(
        OutboxPublisher("unused:9092"), repository=repository, run_once=False, stop=stop
    )
    assert producer.produce.call_count == 2
    first, second = producer.produce.call_args_list
    assert first.args == second.args == (event.topic,)
    for call in (first, second):
        assert call.kwargs["key"] == b"site-1"
        assert call.kwargs["value"] == event.payload
    assert repository.mark_outbox_published.call_count == 2
    repository.mark_outbox_published.assert_called_with(event.event_id)
    repository.mark_outbox_failed.assert_not_called()


def test_event_stop_can_interrupt_a_real_wait() -> None:
    publisher, repository = Mock(), Mock()
    stop = Event()

    def attempt(_role: str, _work: Callable[[], int]) -> int:
        stop.set()
        raise storage_error("57014")

    repository.processes.run.side_effect = attempt
    _run_outbox_publisher(publisher, repository=repository, run_once=False, stop=stop)
    repository.processes.run.assert_called_once()
    publisher.close.assert_called_once()


def test_startup_connection_failure_retries_without_bypassing_schema_gate() -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    repository.verify_schema.side_effect = [storage_error("08006"), None]
    stop.is_set.side_effect = [False, False, True]
    _run_outbox_publisher(publisher, repository=repository, run_once=False, stop=stop)
    assert repository.verify_schema.call_count == 2
    repository.processes.run.assert_called_once()


def test_startup_schema_mismatch_is_never_retried_or_bypassed() -> None:
    publisher, repository, stop = Mock(), Mock(), Mock()
    stop.is_set.return_value = False
    repository.verify_schema.side_effect = RuntimeError("SCHEMA_REVISION_MISMATCH")
    with pytest.raises(RuntimeError, match="SCHEMA_REVISION_MISMATCH"):
        _run_outbox_publisher(
            publisher, repository=repository, run_once=False, stop=stop
        )
    stop.wait.assert_not_called()
    repository.processes.run.assert_not_called()
    publisher.close.assert_called_once()
