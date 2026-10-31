"""Executor-owned progress, independent from leases and dependency readiness."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine, event

from policy_management import local_health


@dataclass
class Marker:
    role: str
    root: str
    phase: str = "loop"
    closed: bool = False
    failed: bool = False
    last_attempt: float | None = None
    last_phase: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_EXECUTOR: ContextVar[Marker | None] = ContextVar("pms_health_executor", default=None)


def _withdraw(marker: Marker) -> None:
    with suppress(OSError):
        (Path(marker.root) / f"{marker.role}.signal").unlink(missing_ok=True)


def progress() -> None:
    """Atomically mark this executor's progress, never an unrelated thread's."""
    marker = _EXECUTOR.get()
    if marker is None:
        return
    with marker.lock:
        if marker.closed:
            return
        now = time.monotonic()
        if (
            marker.last_attempt is not None
            and marker.last_phase == marker.phase
            and 0 <= now - marker.last_attempt < 1
        ):
            return
        marker.last_attempt, marker.last_phase = now, marker.phase
        try:
            raw = local_health.frame(
                marker.role, threading.get_native_id(), marker.phase
            )
            root = Path(marker.root)
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".progress-", dir=root)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(raw)
                os.replace(temporary, root / f"{marker.role}.signal")
            finally:
                Path(temporary).unlink(missing_ok=True)
            marker.failed = False
        except (OSError, ValueError):
            _withdraw(marker)
            if not marker.failed:
                logging.getLogger(__name__).warning(
                    "health_progress_signal_unavailable"
                )
            marker.failed = True


@contextmanager
def monitor(role: str, *, root: str = local_health.ROOT) -> Generator[None]:
    """Withdraw the signal when the exact executor exits."""
    if os.environ.get("AELEV_PMS_HEALTH_ROLE") != role:
        yield
        return
    marker = Marker(role, root)
    token = _EXECUTOR.set(marker)
    try:
        progress()
        yield
    finally:
        with marker.lock:
            marker.closed = True
            _withdraw(marker)
        _EXECUTOR.reset(token)


@contextmanager
def operation(phase: str = "work") -> Generator[None]:
    """Expose a bounded work phase without changing operation deadlines."""
    marker = _EXECUTOR.get()
    if marker is None:
        yield
        return
    with marker.lock:
        previous, marker.phase = marker.phase, phase
    try:
        progress()
        yield
    finally:
        with marker.lock:
            marker.phase = previous
        progress()


def wait(stopped: threading.Event, seconds: float) -> None:
    """Preserve the poll deadline while the waiting executor reports progress."""
    deadline = time.monotonic() + seconds
    while not stopped.is_set():
        progress()
        remaining = deadline - time.monotonic()
        if remaining <= 0 or stopped.wait(min(1, remaining)):
            return


def observe_engine(engine: Engine) -> None:
    """SQL completion advances only the current executor context."""
    if os.environ.get("AELEV_PMS_HEALTH_ROLE") not in local_health.ROLES:
        return

    def completed(*_args: object) -> None:
        progress()

    event.listen(engine, "after_cursor_execute", completed)


async def event_loop() -> None:
    """The API signal follows its actual serving event loop."""
    with monitor("api"):
        while True:
            progress()
            await asyncio.sleep(1)
