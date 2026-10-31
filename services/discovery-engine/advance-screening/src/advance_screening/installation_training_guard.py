"""Exclude new training while the exact old request writers are stopped."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .database_backup_connection import connection
from .installation_activation_probe import verify_schema
from .repository import TRAINING_HOLD_SQL, Repository

TRAINING_REQUEST_LOCK = "advance-screening:training-request"


@contextmanager
def training_guard(
    source: Path = Path("/run/secrets/database"),
) -> Generator[Callable[[], None]]:
    """Hold the existing transaction lock, never write a maintenance flag."""
    if any(
        key.startswith("PG") and key not in {"PG_MAJOR", "PG_VERSION", "PGDATA"}
        for key in os.environ
    ):
        raise ValueError("ASC_INSTALL_DATABASE_INHERITED_OPTIONS_FORBIDDEN")
    connection(source)  # Canonical exact owner, write endpoint and mTLS policy.
    url = make_url((source / "url").read_text().strip())
    if url.password is None:
        url = url.set(password=(source / "password").read_text().strip())
    repository = Repository(url.render_as_string(hide_password=False), mode="SERVICE")
    try:
        verify_schema(repository)
        with repository.engine.connect() as active:
            active.execute(text("SET TRANSACTION READ ONLY"))
            active.execute(text("SET LOCAL statement_timeout='3s'"))
            if not active.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": TRAINING_REQUEST_LOCK},
            ).scalar_one():
                raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_BUSY")

            def check() -> None:
                if active.execute(text(TRAINING_HOLD_SQL)).scalar_one():
                    raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_ACTIVE")
                if (
                    active.execute(
                        text(
                            "SELECT desired_state FROM process_control "
                            "WHERE role='worker'"
                        )
                    ).scalar_one()
                    != "PAUSED"
                ):
                    raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_QUEUE_NOT_PAUSED")

            check()
            yield check
            check()
    except SQLAlchemyError:
        raise ValueError(
            "ASC_INSTALL_TRAINING_QUIESCENCE_DATABASE_UNAVAILABLE"
        ) from None
    finally:
        repository.close()
