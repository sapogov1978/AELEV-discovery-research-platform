"""Transient database loss must not become a schema bypass or a queue command."""

from __future__ import annotations

import logging
import signal
import threading
from typing import cast
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError

from advance_screening import database_retry as retry
from advance_screening import worker
from advance_screening.repository import Repository


class DriverError(Exception):
    def __init__(self, code: str | None) -> None:
        super().__init__("private credential must never be logged")
        self.sqlstate = code


@pytest.mark.parametrize(
    "code,expected",
    [
        (None, True),
        ("08001", True),
        ("08006", True),
        ("57P01", True),
        ("57P02", True),
        ("57P03", True),
        ("53300", True),
        ("55P03", True),
        ("57014", True),
        ("40001", True),
        ("40P01", True),
        ("28P01", False),
        ("42501", False),
        ("42P01", False),
        ("42703", False),
        ("22023", False),
        ("25006", True),
    ],
)
def test_only_transient_database_errors_can_wait(
    code: str | None, expected: bool
) -> None:
    assert (
        retry.transient_database_error(OperationalError(None, None, DriverError(code)))
        is expected
    )


def test_unknown_programming_or_configuration_error_does_not_wait() -> None:
    assert not retry.transient_database_error(
        ProgrammingError(None, None, DriverError(None))
    )
    assert not retry.transient_database_error(RuntimeError("ASC_SCHEMA_NOT_READY"))
    assert retry.transient_database_error(
        DBAPIError(None, None, DriverError(None), connection_invalidated=True)
    )


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    stop = threading.Event()
    monkeypatch.setattr(retry.threading, "Event", lambda: stop)
    delays: list[float | None] = []

    def wait(seconds: float | None = None) -> bool:
        delays.append(seconds)
        return stop.is_set()

    monkeypatch.setattr(stop, "wait", wait)
    signals = Mock()
    monkeypatch.setattr(signal, "signal", signals)
    monkeypatch.setattr(retry, "monotonic", lambda: 100.0)
    pulses, withdraw = Mock(), Mock()
    monkeypatch.setattr(retry, "publish", pulses)
    monkeypatch.setattr(retry, "withdraw", withdraw)
    repository = MagicMock(spec=Repository)
    repository.engine = MagicMock()
    repository.processes = MagicMock()
    return {
        "stop": stop,
        "delays": delays,
        "signals": signals,
        "publish": pulses,
        "withdraw": withdraw,
        "repository": repository,
    }


def test_startup_waits_and_rechecks_exact_schema_before_role_can_start(
    runtime: dict[str, object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    repository = cast(MagicMock, runtime["repository"])
    repository.verify_schema.side_effect = [
        OperationalError(None, None, DriverError(None)),
        OperationalError(None, None, DriverError("57P03")),
        None,
    ]
    with caplog.at_level(logging.INFO):
        assert retry.wait_for_schema(repository, "worker")
    assert repository.verify_schema.call_count == 3
    assert runtime["delays"] == [1, 2]
    assert cast(Mock, runtime["withdraw"]).call_count == 1
    assert (
        len([r for r in caplog.records if r.msg == "advance_screening_database_wait"])
        == 1
    )
    assert "private credential" not in caplog.text
    assert any(r.msg == "advance_screening_database_recovered" for r in caplog.records)
    assert cast(Mock, runtime["signals"]).call_count == 4
    repository.processes.command.assert_not_called()
    repository.engine.begin.assert_not_called()
    assert repository.engine.dispose.call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("ASC_SCHEMA_NOT_READY"),
        RuntimeError("ASC_PROCESS_STATE_INVALID"),
        ProgrammingError(None, None, DriverError("42P01")),
        OperationalError(None, None, DriverError("28P01")),
    ],
)
def test_permanent_startup_failure_is_not_masked(
    runtime: dict[str, object],
    error: Exception,
) -> None:
    repository = cast(MagicMock, runtime["repository"])
    repository.verify_schema.side_effect = error
    with pytest.raises(type(error)):
        retry.wait_for_schema(repository, "worker")
    assert runtime["delays"] == []
    cast(Mock, runtime["withdraw"]).assert_called_once()
    repository.processes.command.assert_not_called()


def test_startup_stop_is_cooperative_and_never_starts_adapters(
    runtime: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = cast(MagicMock, runtime["repository"])
    repository.verify_schema.side_effect = OperationalError(
        None, None, DriverError(None)
    )
    stop = cast(threading.Event, runtime["stop"])

    def stopped(_seconds: float | None = None) -> bool:
        stop.set()
        return True

    monkeypatch.setattr(stop, "wait", stopped)
    assert not retry.wait_for_schema(repository, "consumer")
    assert repository.verify_schema.call_count == 1
    cast(Mock, runtime["withdraw"]).assert_called_once()


def test_backoff_is_capped_and_does_not_refresh_leases(
    runtime: dict[str, object],
) -> None:
    waiting = retry.DatabaseRetries("worker", "fixture")
    for _ in range(10):
        waiting.wait(cast(threading.Event, runtime["stop"]), "RUNNING")
    assert runtime["delays"] == [1, 2, 4, 5, 5, 5, 5, 5, 5, 5]
    assert cast(Mock, runtime["publish"]).call_count == 10
    waiting.recovered()
    waiting.wait(cast(threading.Event, runtime["stop"]), "RUNNING")
    assert cast(list[float], runtime["delays"])[-1] == 1


def test_only_background_roles_can_enter_startup_wait(
    runtime: dict[str, object],
) -> None:
    repository = cast(Repository, runtime["repository"])
    for role in ("api", "migrate", "activate-intake", "other"):
        with pytest.raises(ValueError, match="BACKGROUND_ROLE_REQUIRED"):
            retry.wait_for_schema(repository, role)


def test_running_role_waits_on_database_loss_then_continues_without_restart(
    runtime: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = cast(MagicMock, runtime["repository"])
    presence = Mock(side_effect=[OperationalError(None, None, DriverError(None)), None])
    monkeypatch.setattr(worker, "presence", presence)
    withdraw = Mock()
    monkeypatch.setattr(worker, "withdraw", withdraw)
    stop = cast(threading.Event, runtime["stop"])
    operation = Mock(side_effect=lambda: stop.set() or False)
    worker.run(repository, "outbox", operation, controlled=False, worker_id="fixture")
    assert presence.call_count == 2
    operation.assert_called_once()
    repository.engine.dispose.assert_called_once()
    cast(Mock, runtime["publish"]).assert_called_once()
    withdraw.assert_called_once_with("outbox", "fixture")
    repository.processes.command.assert_not_called()


def test_shutdown_with_database_down_removes_local_marker_without_retrying(
    runtime: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = cast(MagicMock, runtime["repository"])
    repository.engine.begin.side_effect = OperationalError(
        None, None, DriverError(None)
    )
    monkeypatch.setattr(worker, "presence", Mock())
    withdraw = Mock()
    monkeypatch.setattr(worker, "withdraw", withdraw)
    stop = cast(threading.Event, runtime["stop"])

    def operation() -> bool:
        stop.set()
        return False

    worker.run(repository, "outbox", operation, controlled=False, worker_id="fixture")
    withdraw.assert_called_once_with("outbox", "fixture")
    assert repository.engine.begin.call_count == 1


@pytest.mark.parametrize("role", sorted(retry.BACKGROUND_ROLES))
@pytest.mark.parametrize("available", [True, False])
def test_runtime_constructs_no_adapters_before_schema_gate(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    available: bool,
) -> None:
    from advance_screening import contract_artifact, observability
    from advance_screening import repository as persistence
    from advance_screening import runtime as entry

    repository = MagicMock()
    monkeypatch.setattr(persistence, "Repository", Mock(return_value=repository))
    monkeypatch.setattr(entry, "database_url", lambda: "fixture")
    monkeypatch.setattr(contract_artifact, "verify_contract_artifact", Mock())
    monkeypatch.setattr(observability, "configure_logging", Mock())
    monkeypatch.setattr(observability, "validate_telemetry_credentials", Mock())
    monkeypatch.setattr(observability, "configure_telemetry", Mock())
    monkeypatch.setenv("AELEV_ASC_MODE", "SERVICE")
    monkeypatch.setattr("sys.argv", ["runtime", role])
    operation = Mock()
    monkeypatch.setattr(entry, "run_role", operation)

    def gate(_repository: Repository, _role: str) -> bool:
        operation.assert_not_called()
        repository.processes.command.assert_not_called()
        return available

    monkeypatch.setattr(retry, "wait_for_schema", gate)
    entry.main()
    assert operation.call_count == int(available)
    repository.close.assert_called_once()
    repository.processes.command.assert_not_called()
