"""Publish bounded owner-local progress for persistent Deep Screening roles."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import local_health


@dataclass
class Marker:
    role: str
    phase: str = "loop"
    last_attempt: float | None = None
    last_phase: str | None = None


_MARKER: ContextVar[Marker | None] = ContextVar("dss_health_marker", default=None)


def _path(marker: Marker) -> Path:
    return Path(local_health.ROOT) / f"{marker.role}.signal"


def progress() -> None:
    marker = _MARKER.get()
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
    root = Path(local_health.ROOT)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".progress-", dir=root)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(local_health.frame(marker.role, marker.phase))
        os.replace(temporary, _path(marker))
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def monitor(role: str) -> Generator[None]:
    if os.environ.get("AELEV_DSS_HEALTH_ROLE") != role:
        yield
        return
    marker = Marker(role)
    token = _MARKER.set(marker)
    try:
        progress()
        yield
    finally:
        with suppress(OSError):
            _path(marker).unlink(missing_ok=True)
        _MARKER.reset(token)


@contextmanager
def operation(phase: str) -> Generator[None]:
    marker = _MARKER.get()
    if marker is None:
        yield
        return
    previous, marker.phase = marker.phase, phase
    try:
        progress()
        yield
    finally:
        marker.phase = previous
        progress()
