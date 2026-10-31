"""Wait for a transient owned database outage without weakening the schema gate."""

from __future__ import annotations

import logging
import os
import signal
import threading
import uuid
from time import monotonic
from typing import TYPE_CHECKING, Literal

from sqlalchemy.exc import DBAPIError, OperationalError

from .health import publish, withdraw

if TYPE_CHECKING:
    from .repository import Repository

LOGGER = logging.getLogger(__name__)
BACKGROUND_ROLES = frozenset(
    {"consumer", "worker", "trainer", "outbox", "durable-delivery"}
)


def transient_database_error(error: BaseException) -> bool:
    """Only connectivity/resource/transaction failures permit waiting, never DDL."""
    if not isinstance(error, DBAPIError):
        return False
    code = getattr(error.orig, "sqlstate", None)
    if code is not None:
        return isinstance(code, str) and (
            code.startswith("08")
            or code
            in {
                "25006",
                "40001",
                "40P01",
                "53300",
                "55P03",
                "57014",
                "57P01",
                "57P02",
                "57P03",
            }
        )
    # libpq connection failures (including no read-write host) often have no
    # SQLSTATE. No exception text, credentials or query parameters are logged.
    return isinstance(error, OperationalError) or error.connection_invalidated


class DatabaseRetries:
    """Bound the retry frequency, not availability; never renew a job lease."""

    def __init__(self, role: str, worker_id: str) -> None:
        self.role, self.worker_id = role, worker_id
        self.attempt = 0
        self.next_notice = 0.0

    def wait(self, stop: threading.Event, phase: Literal["STARTUP", "RUNNING"]) -> None:
        self.attempt += 1
        delay = min(5, 2 ** min(self.attempt - 1, 3))
        now = monotonic()
        # Progress of THIS loop, not proof of a database commit or readiness.
        # A hung database call cannot refresh it from an independent thread.
        publish(self.role, self.worker_id, now)
        if now >= self.next_notice:
            LOGGER.warning(
                "advance_screening_database_wait",
                extra={
                    "role": self.role,
                    "phase": phase,
                    "reason_code": "ASC_DATABASE_UNAVAILABLE",
                    "attempt": self.attempt,
                    "retry_seconds": delay,
                },
            )
            self.next_notice = now + 60
        stop.wait(delay)

    def recovered(self) -> None:
        if self.attempt:
            LOGGER.info(
                "advance_screening_database_recovered",
                extra={"role": self.role, "attempts": self.attempt},
            )
        self.attempt = 0
        self.next_notice = 0.0


def wait_for_schema(repository: Repository, role: str) -> bool:
    """Run no role adapters until the existing exact schema check succeeds."""
    if role not in BACKGROUND_ROLES:
        raise ValueError("ASC_BACKGROUND_ROLE_REQUIRED")
    stop = threading.Event()
    identifier = f"startup-{role}-{os.getpid()}-{uuid.uuid4()}"
    retries = DatabaseRetries(role, identifier)
    signals = (signal.SIGTERM, signal.SIGINT)
    previous = {sig: signal.getsignal(sig) for sig in signals}
    try:
        for sig in signals:
            signal.signal(sig, lambda _signum, _frame: stop.set())
        while not stop.is_set():
            publish(role, identifier, monotonic())
            try:
                repository.verify_schema()
            except DBAPIError as error:
                if not transient_database_error(error):
                    raise
                # Reconnect through the existing read-write host selection;
                # a live socket may now belong to a demoted PostgreSQL node.
                repository.engine.dispose()
                retries.wait(stop, "STARTUP")
            else:
                retries.recovered()
                return not stop.is_set()
        return False
    finally:
        withdraw(role, identifier)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
