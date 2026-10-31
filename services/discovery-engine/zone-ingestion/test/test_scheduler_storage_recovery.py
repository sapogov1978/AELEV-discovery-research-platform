# pyright: reportPrivateUsage=false
"""Scheduler storage recovery preserves durable deadlines and operator control."""

from __future__ import annotations

import threading
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError, SQLAlchemyError

from zone_ingestion import runtime


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    repository, service = Mock(), Mock()
    repository.processes.work.return_value = MagicMock()
    stop = threading.Event()
    delays: list[float] = []

    def wait(seconds: float) -> bool:
        delays.append(seconds)
        if seconds == 60:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(stop, "wait", wait)
    monkeypatch.setattr(runtime, "_czds_client", Mock())
    monkeypatch.setattr(runtime, "_gateway_transport", Mock())
    monkeypatch.setattr(runtime, "IanaClient", Mock())
    monkeypatch.setenv("AELEV_ZIS_WORKER_POLL_SECONDS", "60")
    return {
        "repository": repository,
        "service": service,
        "stop": stop,
        "delays": delays,
    }


def run_scheduler(values: dict[str, Any]) -> None:
    runtime._schedule_loop(values["repository"], values["service"], values["stop"])


def unavailable() -> OperationalError:
    return OperationalError("private SQL", {"secret": "private value"}, OSError())


def test_scheduler_barrier_has_five_bounded_storage_retries(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = Mock(side_effect=unavailable())
    monkeypatch.setattr(runtime, "_schedule_metadata", metadata)
    with pytest.raises(RuntimeError, match="STORAGE_RETRIES_EXHAUSTED") as raised:
        run_scheduler(scheduler)
    assert scheduler["delays"] == [1, 2, 5, 10, 30]
    assert metadata.call_count == 6
    scheduler["repository"].enqueue_available_zones.assert_not_called()
    formatted = "".join(traceback.format_exception(raised.value))
    assert "private SQL" not in formatted and "private value" not in formatted


def test_success_resets_only_the_consecutive_storage_retry_counter(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = Mock(side_effect=[unavailable(), None, unavailable(), None])
    monkeypatch.setattr(runtime, "_schedule_metadata", metadata)
    waits: list[float] = scheduler["delays"]

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        if waits.count(60) == 2:
            scheduler["stop"].set()
        return scheduler["stop"].is_set()

    monkeypatch.setattr(scheduler["stop"], "wait", wait)
    run_scheduler(scheduler)
    assert waits == [1, 60, 1, 60]
    assert scheduler["repository"].enqueue_available_zones.call_count == 2


def test_stop_interrupts_storage_backoff_without_another_attempt(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = Mock(side_effect=unavailable())
    monkeypatch.setattr(runtime, "_schedule_metadata", metadata)

    def wait(seconds: float) -> bool:
        scheduler["delays"].append(seconds)
        scheduler["stop"].set()
        return True

    monkeypatch.setattr(scheduler["stop"], "wait", wait)
    run_scheduler(scheduler)
    assert scheduler["delays"] == [1] and metadata.call_count == 1


def test_permanent_sql_failure_is_not_retried_or_logged_with_parameters(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = ProgrammingError("private SQL", {"secret": "private value"}, OSError())
    monkeypatch.setattr(runtime, "_schedule_metadata", Mock(side_effect=failure))
    with pytest.raises(RuntimeError, match="STORAGE_REJECTED") as raised:
        run_scheduler(scheduler)
    assert scheduler["delays"] == []
    formatted = "".join(traceback.format_exception(raised.value))
    assert "private SQL" not in formatted and "private value" not in formatted


def test_non_storage_metadata_failure_is_not_hidden_as_maintenance_warning(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runtime, "_schedule_metadata", Mock(side_effect=ValueError("bad configuration"))
    )
    with pytest.raises(ValueError, match="bad configuration"):
        run_scheduler(scheduler)
    assert scheduler["delays"] == []


def test_initial_deadline_read_recovers_without_metadata_request(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = scheduler["repository"]
    repository.processes.work.return_value.__enter__.return_value = True
    future = datetime.now(UTC) + timedelta(days=1)
    repository.next_sync_scheduled_at.side_effect = [unavailable(), future, future]
    sync = Mock()
    monkeypatch.setattr(runtime, "_sync_metadata", sync)
    run_scheduler(scheduler)
    assert scheduler["delays"] == [1, 60]
    assert repository.next_sync_scheduled_at.call_count == 3
    sync.assert_not_called()


def test_lost_control_finalization_does_not_repeat_committed_metadata_fetch(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = scheduler["repository"]
    now = datetime.now(UTC)
    deadlines = {
        "IANA_CATALOGUE_SYNC": now - timedelta(days=1),
        "CZDS_ACCESS_SYNC": now + timedelta(days=1),
    }
    fail = [True]

    @contextmanager
    def work(role: str) -> Iterator[bool]:
        yield True
        if role == "iana-catalogue" and fail[0]:
            fail[0] = False
            raise unavailable()

    repository.processes.work.side_effect = work

    def next_deadline(kind: str, *, default: datetime) -> datetime:
        return deadlines[kind]

    repository.next_sync_scheduled_at.side_effect = next_deadline

    def committed_metadata(*args: Any) -> datetime:
        kind = args[5]
        deadlines[kind] = now + timedelta(days=1)
        return deadlines[kind]

    sync = Mock(side_effect=committed_metadata)
    monkeypatch.setattr(runtime, "_sync_metadata", sync)
    run_scheduler(scheduler)
    assert scheduler["delays"] == [1, 60]
    assert sync.call_count == 1
    assert repository.processes.mark_completed.call_count == 1
    assert repository.next_sync_scheduled_at.call_count == 3


def test_paused_metadata_roles_do_not_read_or_fetch(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = scheduler["repository"]
    repository.processes.work.return_value.__enter__.return_value = False
    sync = Mock()
    monkeypatch.setattr(runtime, "_sync_metadata", sync)
    run_scheduler(scheduler)
    repository.next_sync_scheduled_at.assert_not_called()
    sync.assert_not_called()


@pytest.mark.parametrize(
    "sqlstate,expected",
    [
        (None, True),
        ("08006", True),
        ("53300", True),
        ("40001", True),
        ("40P01", True),
        ("57014", True),
        ("57P03", True),
        ("28000", False),
        ("42P01", False),
        (42, False),
    ],
)
def test_storage_classification(sqlstate: object, expected: bool) -> None:
    class DriverError(OSError):
        def __init__(self, state: object) -> None:
            super().__init__()
            self.sqlstate = state

    failure = DriverError(sqlstate)
    error = OperationalError(None, None, failure)
    assert runtime._transient_scheduler_storage_error(error) is expected


def test_maintenance_storage_failure_uses_same_bounded_policy(
    scheduler: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "_schedule_metadata", Mock())
    scheduler["repository"].enqueue_available_zones.side_effect = unavailable()
    with pytest.raises(RuntimeError, match="STORAGE_RETRIES_EXHAUSTED"):
        run_scheduler(scheduler)
    assert scheduler["delays"] == [1, 2, 5, 10, 30]


def test_scheduler_pool_timeout_is_transient() -> None:
    assert runtime._transient_scheduler_storage_error(runtime.StorageTimeoutError())
    assert not runtime._transient_scheduler_storage_error(SQLAlchemyError())
