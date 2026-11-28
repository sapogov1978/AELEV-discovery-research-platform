"""Keep one changing dispatch lease fenced throughout incremental research."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager

from .research import ResearchError
from .storage import Lease


class ResearchInterrupted(ResearchError):
    """A control boundary suspended work without a semantic model decision."""


class ResearchLeaseGuard:
    """Serialize renewal with the atomic transition to a new dispatch attempt.

    Renewal is not progress. A stalled operation eventually stops extending its
    lease, while confirmed resource/checkpoint work refreshes the progress clock.
    """

    def __init__(
        self,
        lease: Lease,
        renew: Callable[[Lease], bool],
        *,
        interval: float = 15,
        maximum_idle: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.lease = lease
        self._renew = renew
        self._interval = interval
        self._maximum_idle = maximum_idle
        self._clock = clock
        self._last_progress = clock()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> ResearchLeaseGuard:
        self._thread = threading.Thread(
            target=self._heartbeat, name="deep-research-lease", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval + 1)
            if self._thread.is_alive():
                self._lost.set()
                raise ResearchError("DSS_RESEARCH_LEASE_RENEWAL_STUCK")

    def _heartbeat(self) -> None:
        while not self._stop.wait(self._interval):
            with self._lock:
                if self._stop.is_set():
                    return
                if self._clock() - self._last_progress > self._maximum_idle:
                    self._lost.set()
                    return
                try:
                    valid = self._renew(self.lease)
                except Exception:
                    self._lost.set()
                    return
                if not valid:
                    self._lost.set()
                    return

    def check(self) -> None:
        if self._clock() - self._last_progress > self._maximum_idle:
            self._lost.set()
        if self._lost.is_set():
            raise ResearchError("DSS_RESEARCH_LEASE_LOST")

    def progressed(self) -> None:
        with self._operation_lock():
            self.check()
            self._last_progress = self._clock()

    @contextmanager
    def _operation_lock(self) -> Generator[None]:
        # A stalled heartbeat must not prevent the main thread from reaching
        # the bounded exit path. SQL timeouts start after a connection exists.
        if not self._lock.acquire(timeout=self._interval + 1):
            self._lost.set()
            self._stop.set()
            raise ResearchError("DSS_RESEARCH_LEASE_RENEWAL_STUCK")
        try:
            yield
        finally:
            self._lock.release()

    @contextmanager
    def transition(self) -> Generator[None]:
        """A committed new attempt must replace the lease before renewal runs."""
        with self._operation_lock():
            self.check()
            yield

    def replace(self, lease: Lease) -> None:
        with self._operation_lock():
            self.check()
            self.lease = lease
            self._last_progress = self._clock()

    def finished(self) -> None:
        """Stop renewal before committing a final result or releasing work."""
        self._stop.set()
