"""Progress belongs to each main executor, never its background SQL sampler."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, event

from base_screening import local_health


@dataclass
class Marker:
    role: str
    slot: int
    root: str
    phase: str = "loop"
    failed: bool = False
    last_attempt: float | None = None
    last_phase: str | None = None


class Executor(threading.local):
    marker: Marker | None = None


_EXECUTOR = Executor()


def progress() -> None:
    marker = _EXECUTOR.marker
    if marker is None:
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
        _publish(marker)
        marker.failed = False
    except (OSError, ValueError):
        _withdraw(marker)
        if not marker.failed:
            logging.getLogger(__name__).warning("health_progress_signal_unavailable")
        marker.failed = True


def _withdraw(marker: Marker) -> None:
    # A stale marker still expires; never turn a probe error into SKIP.
    with suppress(OSError):
        (Path(marker.root) / f"{marker.role}-{marker.slot}.signal").unlink(
            missing_ok=True
        )


def _publish(marker: Marker) -> None:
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


@contextmanager
def monitor(
    role: str, *, slot: int = 0, root: str = local_health.ROOT
) -> Generator[None]:
    if os.environ.get("AELEV_BSS_HEALTH_ROLE") != role:
        yield
        return
    previous = _EXECUTOR.marker
    _EXECUTOR.marker = Marker(role, slot, root)
    try:
        progress()
        yield
    finally:
        _EXECUTOR.marker = previous
        _withdraw(Marker(role, slot, root))


@contextmanager
def operation(phase: str = "work") -> Generator[None]:
    marker = _EXECUTOR.marker
    if marker is None:
        yield
        return
    previous = marker.phase
    marker.phase = phase
    try:
        progress()
        yield
    finally:
        marker.phase = previous
        progress()


def observe_engine(engine: Engine) -> None:
    if os.environ.get("AELEV_BSS_HEALTH_ROLE") not in local_health.ROLES:
        return

    def completed(*_args: object) -> None:
        progress()  # No marker in the independent heartbeat/resource thread.

    event.listen(engine, "after_cursor_execute", completed)


async def api_loop(*, root: str = local_health.ROOT) -> None:
    with monitor("api", root=root):
        while True:
            progress()
            await asyncio.sleep(1)
