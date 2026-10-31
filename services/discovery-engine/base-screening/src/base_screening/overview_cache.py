"""Bounded shared statistics snapshot, without autonomous background refresh."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from datetime import date, datetime

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as StorageTimeoutError


class OverviewUnavailable(RuntimeError):
    """A transient storage failure, never a successful zero or stale snapshot."""

    retry_after = 2

    def __init__(self) -> None:
        super().__init__("Обзор временно недоступен. Повторите запрос позже.")


def _json_default(value: object) -> str:
    # Match the existing REST datetime representation, not datetime.__str__.
    return value.isoformat() if isinstance(value, date | datetime) else str(value)


class OverviewCache:
    def __init__(
        self, overview: Callable[[], object], *, ttl_seconds: float = 2
    ) -> None:
        self._overview = overview
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._expires = 0.0
        self._payload = ""
        self._retry_at = 0.0

    def get(self) -> str:
        with self._lock:
            if time.monotonic() < self._retry_at:
                raise OverviewUnavailable()
            if time.monotonic() >= self._expires:
                try:
                    self._payload = json.dumps(
                        self._overview(), default=_json_default, sort_keys=True
                    )
                except (OperationalError, InterfaceError, StorageTimeoutError) as error:
                    self._retry_at = time.monotonic() + OverviewUnavailable.retry_after
                    raise OverviewUnavailable() from error
                self._retry_at = 0.0
                self._expires = time.monotonic() + self._ttl
            return self._payload
