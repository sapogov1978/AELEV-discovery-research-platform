"""No network or live stores: exercise slot limits and shutdown semantics."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import pytest

from base_screening.parallel_workers import run_parallel_workers, validate_concurrency


@pytest.mark.parametrize("value", [0, -1, 33])
def test_invalid_limits(value: int) -> None:
    with pytest.raises(ValueError, match="concurrency"):
        validate_concurrency(value)


def test_exact_bounded_concurrency_and_independent_slots() -> None:
    entered = Barrier(5)
    release = Event()
    slots: set[int] = set()
    lock = Lock()

    def run(slot: int, stop: Event) -> None:
        with lock:
            slots.add(slot)
        entered.wait(timeout=5)
        assert release.wait(timeout=5)
        assert not stop.is_set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(run_parallel_workers, run, concurrency=4)
        entered.wait(timeout=5)
        assert slots == {0, 1, 2, 3}
        release.set()
        result.result(timeout=5)


def test_slot_failure_stops_peers_and_is_not_hidden() -> None:
    entered = Barrier(3)
    stopped = Event()

    def run(slot: int, stop: Event) -> None:
        entered.wait(timeout=5)
        if slot == 0:
            raise RuntimeError("test worker failed")
        assert stop.wait(timeout=5)
        stopped.set()

    with pytest.raises(RuntimeError, match="test worker failed"):
        run_parallel_workers(run, concurrency=3)
    assert stopped.is_set()
