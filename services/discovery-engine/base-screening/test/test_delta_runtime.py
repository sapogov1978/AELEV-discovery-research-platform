# pyright: reportPrivateUsage=false
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError
from test_kafka_roundtrip import _event
from test_outbox_runtime import storage_error

from base_screening import runtime
from base_screening.contracts import EXPECTED_TOPIC
from base_screening.observability import JsonFormatter
from base_screening.runtime import _run_delta_consumer
from base_screening.transport import LIFECYCLE_TOPIC, DeltaConsumer


def controlled_work(role: str, work: Callable[[], bool]) -> bool:
    assert role == "delta-consumer"
    return work()


def test_schema_connection_retry_precedes_kafka_session_creation() -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.verify_schema.side_effect = [storage_error("08006"), None]
    repository.processes.run.side_effect = controlled_work
    factory.return_value.run_once.return_value = False
    stop.is_set.side_effect = [False, False, True]
    _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    assert repository.verify_schema.call_count == 2
    factory.assert_called_once_with()
    factory.return_value.run_once.assert_called_once_with(repository, 1.0)
    factory.return_value.close.assert_called_once_with()
    assert [call.args[0] for call in stop.wait.call_args_list] == [1, 1]


def test_schema_mismatch_does_not_create_consumer_or_retry() -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.verify_schema.side_effect = RuntimeError("SCHEMA_REVISION_MISMATCH")
    stop.is_set.return_value = False
    with pytest.raises(RuntimeError, match="SCHEMA_REVISION_MISMATCH"):
        _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    factory.assert_not_called()
    repository.processes.run.assert_not_called()
    stop.wait.assert_not_called()


@pytest.mark.parametrize("kind", ["delta", "quarantine", "lifecycle"])
def test_failure_after_poll_reopens_from_committed_offsets(
    monkeypatch: pytest.MonkeyPatch, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    first, following = Mock(), Mock()
    for message, offset, event_id in (
        (first, 10, "00000000-0000-4000-8000-000000000010"),
        (following, 11, "00000000-0000-4000-8000-000000000011"),
    ):
        message.error.return_value = None
        message.topic.return_value = EXPECTED_TOPIC
        message.partition.return_value = 0
        message.offset.return_value = offset
        message.value.return_value = _event(event_id)
    if kind == "lifecycle":
        first.topic.return_value = LIFECYCLE_TOPIC
    if kind == "quarantine":
        first.value.return_value = b"not a supported event"

    previous, replacement = Mock(), Mock()
    previous.poll.side_effect = [first]
    replacement.poll.side_effect = [first, following]
    native = Mock(side_effect=[previous, replacement])
    monkeypatch.setattr("base_screening.transport.Consumer", native)
    repository, stop = Mock(), Mock()
    stopped = False
    commits: list[object] = []

    def committed(*, message: object, asynchronous: bool) -> None:
        nonlocal stopped
        assert asynchronous is False
        commits.append(message)
        if message is following:
            stopped = True

    previous.commit.side_effect = replacement.commit.side_effect = committed
    stop.is_set.side_effect = lambda: stopped
    repository.processes.run.side_effect = controlled_work
    apply = repository.quarantine if kind == "quarantine" else repository.accept
    if kind == "lifecycle":
        apply = Mock()
        monkeypatch.setattr(
            "base_screening.delegation_lifecycle.accept_lifecycle", apply
        )
    apply.side_effect = [storage_error("08006"), None, None]

    _run_delta_consumer(
        lambda: DeltaConsumer({}, "exact-owned-group"),
        repository=repository,
        run_once=False,
        stop=stop,
    )
    assert len(native.call_args_list) == 2
    for call in native.call_args_list:
        assert call.args[0]["group.id"] == "exact-owned-group"
        assert call.args[0]["enable.auto.commit"] is False
        assert call.args[0]["isolation.level"] == "read_committed"
    previous.poll.assert_called_once()
    assert replacement.poll.call_count == 2
    previous.close.assert_called_once()
    replacement.close.assert_called_once()
    previous.commit.assert_not_called()
    assert commits == [first, following]
    assert apply.call_args_list[0] == apply.call_args_list[1]
    stop.wait.assert_called_once_with(1.0)
    assert "private" not in caplog.text
    record = next(
        r for r in caplog.records if r.message == "delta_consumer_storage_retry"
    )
    logged = json.loads(JsonFormatter().format(record))
    assert logged["reason_code"] == "STORAGE_CONNECTION_FAILURE"
    assert logged["attempt_count"] == 1 and logged["retry_seconds"] == 1
    assert "private" not in json.dumps(logged)


def test_control_read_failure_does_not_reuse_an_active_session() -> None:
    repository, first, second, factory, stop = Mock(), Mock(), Mock(), Mock(), Mock()
    factory.side_effect = [first, second]
    steps = 0

    def work(_role: str, consume: Callable[[], bool]) -> bool:
        nonlocal steps
        steps += 1
        if steps == 2:
            raise storage_error("57014")
        return consume()

    repository.processes.run.side_effect = work
    stop.is_set.side_effect = [False, False, False, True]
    _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    first.run_once.assert_called_once()
    second.run_once.assert_called_once()
    first.close.assert_called_once()
    second.close.assert_called_once()
    stop.wait.assert_called_once_with(1)
    assert repository.verify_schema.call_count == 1


def test_consumer_exhausts_five_retries_without_resetting_external_budget(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    error = storage_error("57014")
    repository.processes.run.side_effect = error
    stop.is_set.return_value = False
    with pytest.raises(OperationalError) as raised:
        _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    assert raised.value is error
    assert repository.processes.run.call_count == 6
    factory.assert_not_called()
    assert [call.args[0] for call in stop.wait.call_args_list] == [1, 2, 5, 10, 30]
    assert "delta_consumer_storage_retry_exhausted" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("run_once,sqlstate", [(True, "08006"), (False, "28P01")])
def test_single_run_and_permanent_error_never_retry(
    run_once: bool, sqlstate: str
) -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.processes.run.side_effect = controlled_work
    factory.return_value.run_once.side_effect = storage_error(sqlstate)
    stop.is_set.return_value = False
    with pytest.raises(OperationalError):
        _run_delta_consumer(
            factory, repository=repository, run_once=run_once, stop=stop
        )
    factory.assert_called_once()
    factory.return_value.close.assert_called_once()
    stop.wait.assert_not_called()


def test_paused_process_does_not_create_kafka_session() -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.processes.run.return_value = None
    stop.is_set.side_effect = [False, True]
    _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    factory.assert_not_called()
    stop.wait.assert_called_once_with(1)


def test_stop_during_retry_prevents_reconnect() -> None:
    repository, factory = Mock(), Mock()
    stopped = Event()
    repository.processes.run.side_effect = controlled_work

    def fail(*_args: object) -> None:
        stopped.set()
        raise storage_error("08006")

    factory.return_value.run_once.side_effect = fail
    _run_delta_consumer(factory, repository=repository, run_once=False, stop=stopped)
    factory.assert_called_once()
    factory.return_value.close.assert_called_once()


def test_single_run_returns_after_one_callback() -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.processes.run.side_effect = controlled_work
    stop.is_set.return_value = False
    _run_delta_consumer(factory, repository=repository, run_once=True, stop=stop)
    factory.return_value.run_once.assert_called_once_with(repository, 10.0)
    factory.return_value.close.assert_called_once()
    stop.wait.assert_not_called()


def test_ambiguous_close_failure_stops_without_second_session() -> None:
    repository, factory, stop = Mock(), Mock(), Mock()
    repository.processes.run.side_effect = controlled_work
    factory.return_value.run_once.side_effect = storage_error("08006")
    factory.return_value.close.side_effect = RuntimeError("KAFKA_CLOSE_UNCONFIRMED")
    stop.is_set.return_value = False
    with pytest.raises(RuntimeError, match="KAFKA_CLOSE_UNCONFIRMED"):
        _run_delta_consumer(factory, repository=repository, run_once=False, stop=stop)
    factory.assert_called_once()
    factory.return_value.close.assert_called_once()
    stop.wait.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        "consumer",
        "consume-once",
        "outbox-publisher",
        "publish-once",
        "api",
        "triage-worker",
        "triage-once",
    ],
)
@pytest.mark.parametrize(
    "sqlstate,reason",
    [("28P01", "STORAGE_SQLSTATE_28P01"), ("private", "STORAGE_PERMANENT_FAILURE")],
)
def test_cli_fatal_sql_does_not_print_statement_or_parameters(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    command: str,
    sqlstate: str,
    reason: str,
) -> None:
    monkeypatch.setattr(sys, "argv", ["base-screening", command])
    monkeypatch.setattr(runtime, "_run", Mock(side_effect=storage_error(sqlstate)))
    monkeypatch.setattr(runtime.health, "monitor", Mock(return_value=nullcontext()))
    with pytest.raises(SystemExit) as stopped:
        runtime.main()
    assert stopped.value.code == 1 and stopped.value.__suppress_context__
    assert "private" not in caplog.text
    assert "private" not in capsys.readouterr().err
    record = next(
        r for r in caplog.records if r.message == "base_screening_storage_failed"
    )
    document = json.loads(JsonFormatter().format(record))
    assert document["reason_code"] == reason
    assert document["operation"] == command and document["outcome"] == "FAILED"
