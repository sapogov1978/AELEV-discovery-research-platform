"""Progress follows an executor context, never its independent SQL lease thread."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine, event

from . import local_health


@dataclass
class Marker:
    role: str
    slot: int
    root: str
    phase: str = "loop"
    failed: bool = False
    closed: bool = False
    last_attempt: float | None = None
    last_phase: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_EXECUTOR: ContextVar[Marker | None] = ContextVar("zis_health_executor", default=None)


def _withdraw(marker: Marker) -> None:
    with suppress(OSError):
        (Path(marker.root) / f"{marker.role}-{marker.slot}.signal").unlink(
            missing_ok=True
        )


def progress() -> None:
    marker = _EXECUTOR.get()
    if marker is None:
        return
    with marker.lock:
        if marker.closed:
            return
        now = local_health.time.monotonic()
        if (
            marker.last_attempt is not None
            and marker.last_phase == marker.phase
            and 0 <= now - marker.last_attempt < 1
        ):
            return
        marker.last_attempt, marker.last_phase = now, marker.phase
        try:
            raw = local_health.frame(
                marker.role, marker.slot, threading.get_native_id(), marker.phase
            )
            root = Path(marker.root)
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".progress-", dir=root)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(raw)
                os.replace(temporary, root / f"{marker.role}-{marker.slot}.signal")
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
def monitor(
    role: str, *, slot: int = 0, root: str = local_health.ROOT
) -> Generator[None]:
    if os.environ.get("AELEV_ZIS_HEALTH_ROLE") != role:
        yield
        return
    marker = Marker(role, slot, root)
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


def observe_engine(engine: Engine) -> None:
    if os.environ.get("AELEV_ZIS_HEALTH_ROLE") not in local_health.ROLES:
        return

    def completed(*_args: object) -> None:
        progress()

    event.listen(engine, "after_cursor_execute", completed)


async def event_loop(role: str = "api", *, slot: int = 0) -> None:
    with monitor(role, slot=slot):
        while True:
            progress()
            await asyncio.sleep(1)
