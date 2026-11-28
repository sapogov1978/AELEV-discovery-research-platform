"""Lease renewal must stop before final writes and never disguise a stall."""

# The concurrency tests deliberately synchronize the guard's internal thread.
# pyright: reportPrivateUsage=false

from __future__ import annotations

import threading
from typing import cast

import pytest

from deep_screening.research import ResearchError
from deep_screening.research_execution import ResearchLeaseGuard
from deep_screening.storage import Lease


def test_idle_boundary_refuses_new_work_before_the_next_heartbeat() -> None:
    clock = [0.0]
    guard = ResearchLeaseGuard(
        cast(Lease, object()), lambda _: True, interval=60, clock=lambda: clock[0]
    )
    with guard:
        clock[0] = 301
        with pytest.raises(ResearchError, match="LEASE_LOST"):
            guard.check()


def test_finished_stops_a_heartbeat_already_waiting_for_transition_lock() -> None:
    renewed: list[object] = []
    acquired = threading.Event()
    release = threading.Event()
    guard = ResearchLeaseGuard(
        cast(Lease, object()),
        lambda lease: renewed.append(lease) is None,
        interval=0.01,
    )
    # A deterministic substitute for Event.wait exposes the awakened heartbeat
    # immediately before it tries the transition lock.
    original_wait = guard._stop.wait

    def awakened(timeout: float | None = None) -> bool:
        if original_wait(timeout):
            return True
        acquired.set()
        assert release.wait(2)
        return False

    guard._stop.wait = awakened  # type: ignore[method-assign]
    with guard, guard.transition():
        assert acquired.wait(2)
        guard.finished()
        release.set()
    assert renewed == []


def test_stuck_renewal_prevents_final_write_and_eventually_exits() -> None:
    entered, release = threading.Event(), threading.Event()

    def renew(_lease: Lease) -> bool:
        entered.set()
        assert release.wait(3)
        return True

    guard = ResearchLeaseGuard(cast(Lease, object()), renew, interval=0.01)
    try:
        with pytest.raises(ResearchError, match="RENEWAL_STUCK"), guard:
            assert entered.wait(2)
            guard.finished()
    finally:
        release.set()
        if guard._thread is not None:
            guard._thread.join(2)
            assert not guard._thread.is_alive()
    with pytest.raises(ResearchError, match="LEASE_LOST"):
        guard.check()


def test_stuck_renewal_cannot_block_the_main_transition_indefinitely() -> None:
    entered, release = threading.Event(), threading.Event()
    wrote = False

    def renew(_lease: Lease) -> bool:
        entered.set()
        assert release.wait(5)
        return True

    guard = ResearchLeaseGuard(cast(Lease, object()), renew, interval=0.01)
    try:
        with pytest.raises(ResearchError, match="RENEWAL_STUCK"), guard:
            assert entered.wait(2)
            with guard.transition():
                wrote = True
    finally:
        release.set()
        if guard._thread is not None:
            guard._thread.join(2)
            assert not guard._thread.is_alive()
    assert not wrote
