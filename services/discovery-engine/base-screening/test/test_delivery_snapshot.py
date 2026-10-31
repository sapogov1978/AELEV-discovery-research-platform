"""Slow owner-local measurements never block HTTP or spawn parallel scans."""

import threading
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any, cast
from unittest.mock import Mock

import pytest
from aelev_delivery.read_projection import PostgresSnapshotStore
from aelev_delivery.snapshot import DeliverySnapshot, SnapshotUnavailable


@pytest.fixture
def pending_reads(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    pending: list[Callable[[], None]] = []

    class DeferredThread:
        def __init__(
            self, *, target: Callable[..., None], args: tuple[Any, ...], **_: Any
        ) -> None:
            self.run = lambda: target(*args)

        def start(self) -> None:
            pending.append(self.run)

    monkeypatch.setattr("aelev_delivery.snapshot.threading.Thread", DeferredThread)
    return pending


def test_warming_is_nonblocking_and_has_one_reader(
    pending_reads: list[Callable[[], None]],
) -> None:
    snapshot = DeliverySnapshot(lambda: {"items": [1]})
    for _ in range(100):
        with pytest.raises(SnapshotUnavailable) as unavailable:
            snapshot.get()
        assert unavailable.value.retry_after == 5
    assert len(pending_reads) == 1
    pending_reads.pop()()
    value = snapshot.get()
    assert value["items"] == [1]
    assert value["refreshing"] is False
    assert value["measured_at"]


def test_stale_snapshot_stays_available_during_refresh(
    pending_reads: list[Callable[[], None]],
) -> None:
    clock = [0.0]
    reads = iter([{"received": 1}, {"received": 2}])
    snapshot = DeliverySnapshot(lambda: next(reads), clock=lambda: clock[0])
    snapshot.warm()
    pending_reads.pop()()
    clock[0] = 301
    assert snapshot.get()["received"] == 1
    assert snapshot.get()["refreshing"] is True
    assert len(pending_reads) == 1
    pending_reads.pop()()
    assert snapshot.get()["received"] == 2


def test_failure_retains_good_values_and_backs_off(
    pending_reads: list[Callable[[], None]],
) -> None:
    clock = [0.0]
    failed = [False]

    def read() -> dict[str, Any]:
        if failed[0]:
            raise RuntimeError("private database details must not escape")
        return {"received": 9}

    snapshot = DeliverySnapshot(read, clock=lambda: clock[0])
    snapshot.warm()
    pending_reads.pop()()
    clock[0], failed[0] = 301, True
    snapshot.get()
    pending_reads.pop()()
    value = snapshot.get()
    assert value["received"] == 9
    assert value["refresh_error"] == "RuntimeError"
    assert not pending_reads
    clock[0] = 332
    snapshot.get()
    assert len(pending_reads) == 1


def test_failed_first_read_remains_unknown_not_zero(
    pending_reads: list[Callable[[], None]],
) -> None:
    def read() -> dict[str, Any]:
        raise TimeoutError()

    snapshot = DeliverySnapshot(read)
    snapshot.warm()
    pending_reads.pop()()
    with pytest.raises(SnapshotUnavailable) as unavailable:
        snapshot.get()
    assert unavailable.value.retry_after == 30
    assert not pending_reads


def test_shutdown_discards_inflight_result_and_never_restarts(
    pending_reads: list[Callable[[], None]],
) -> None:
    snapshot = DeliverySnapshot(lambda: {"received": 1})
    snapshot.warm()
    snapshot.close()
    pending_reads.pop()()
    with pytest.raises(SnapshotUnavailable):
        snapshot.get()
    snapshot.warm()
    assert not pending_reads


def test_concurrent_http_reads_never_start_duplicate_sql_scans() -> None:
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls: list[int] = []

    def read() -> dict[str, Any]:
        calls.append(1)
        entered.set()
        assert release.wait(3)
        finished.set()
        return {"received": 1}

    snapshot = DeliverySnapshot(read)
    snapshot.warm()
    assert entered.wait(3)
    try:
        for _ in range(100):
            with pytest.raises(SnapshotUnavailable):
                snapshot.get()
        assert len(calls) == 1
    finally:
        release.set()
        assert finished.wait(3)
        snapshot.close()


def test_refresh_interval_starts_after_slow_read_completes(
    pending_reads: list[Callable[[], None]],
) -> None:
    clock = [0.0]

    def read() -> dict[str, Any]:
        clock[0] = 3600
        return {"received": 7}

    snapshot = DeliverySnapshot(read, clock=lambda: clock[0])
    snapshot.warm()
    pending_reads.pop()()
    assert snapshot.get()["received"] == 7
    assert not pending_reads
    clock[0] = 3901
    snapshot.get()
    assert len(pending_reads) == 1


@pytest.fixture
def pending_timers(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[float, Callable[[], None], list[bool]]]:
    timers: list[tuple[float, Callable[[], None], list[bool]]] = []

    class DeferredTimer:
        daemon = False

        def __init__(self, interval: float, function: Callable[[], None]) -> None:
            self.item = (interval, function, [False])

        def start(self) -> None:
            timers.append(self.item)

        def cancel(self) -> None:
            self.item[2][0] = True

    monkeypatch.setattr("aelev_delivery.snapshot.threading.Timer", DeferredTimer)
    return timers


def empty_store() -> Mock:
    def saved(value: dict[str, Any]) -> dict[str, Any]:
        return value

    store = Mock(spec=PostgresSnapshotStore)
    store.load.return_value = None
    store.lease.return_value = nullcontext(True)
    store.save.side_effect = saved
    return store


def test_cold_preparation_resumes_without_an_http_request(
    pending_reads: list[Callable[[], None]],
    pending_timers: list[tuple[float, Callable[[], None], list[bool]]],
) -> None:
    clock = [0.0]
    store = empty_store()
    read = Mock(side_effect=[TimeoutError(), {"received": 7}])
    snapshot = DeliverySnapshot(
        read, clock=lambda: clock[0], store=cast(PostgresSnapshotStore, store)
    )
    snapshot.warm()
    pending_reads.pop()()
    delay, resume, _cancelled = pending_timers.pop()
    assert delay == 30
    clock[0] = 31
    resume()
    assert len(pending_reads) == 1
    pending_reads.pop()()
    assert snapshot.get()["received"] == 7
    assert not pending_timers
    snapshot.close()


def test_shutdown_cancels_cold_retry_and_cannot_reopen_the_store(
    pending_reads: list[Callable[[], None]],
    pending_timers: list[tuple[float, Callable[[], None], list[bool]]],
) -> None:
    store = empty_store()
    snapshot = DeliverySnapshot(
        Mock(side_effect=TimeoutError()), store=cast(PostgresSnapshotStore, store)
    )
    snapshot.warm()
    pending_reads.pop()()
    _delay, resume, cancelled = pending_timers.pop()
    snapshot.close()
    store.load.reset_mock()
    assert cancelled[0]
    resume()
    assert not pending_reads
    store.load.assert_not_called()


def test_cold_replica_waits_for_the_active_reader_without_operator_polling(
    pending_reads: list[Callable[[], None]],
    pending_timers: list[tuple[float, Callable[[], None], list[bool]]],
) -> None:
    store = empty_store()
    store.lease.return_value = nullcontext(False)
    read = Mock()
    snapshot = DeliverySnapshot(read, store=cast(PostgresSnapshotStore, store))
    snapshot.warm()
    pending_reads.pop()()
    assert pending_timers[0][0] == 5
    read.assert_not_called()
    snapshot.close()


@pytest.mark.parametrize("slots", [1, 4, 32])
@pytest.mark.parametrize("readers", [0, 2])
def test_repository_pool_retains_fewer_idle_sessions_without_reducing_capacity(
    monkeypatch: pytest.MonkeyPatch, slots: int, readers: int
) -> None:
    from base_screening.repository import Repository

    engine = Mock()
    factory = Mock(return_value=engine)
    monkeypatch.setattr("base_screening.repository.create_engine", factory)
    monkeypatch.setattr("base_screening.repository.ProcessController", Mock())
    repository = Repository(
        "postgresql+psycopg://unused@localhost/unused",
        concurrent_workers=slots,
        background_readers=readers,
    )
    options = factory.call_args.kwargs
    assert options["pool_size"] == slots
    assert options["pool_size"] + options["max_overflow"] == 2 * slots + 3 + 2 * readers
    repository.close()
