"""Verify training lock exclusion using only the owner's read-only SQL sessions."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from advance_screening.installation_training_guard import training_guard
from advance_screening.queue import Queue
from advance_screening.repository import Repository


def main() -> None:
    source = Path("/run/secrets/database")
    url = make_url((source / "url").read_text().strip())
    if url.password is None:
        url = url.set(password=(source / "password").read_text().strip())
    repository = Repository(url.render_as_string(hide_password=False), mode="SERVICE")
    key = "advance-screening:training-request"
    try:
        repository.verify_schema()
        with training_guard() as check:
            with repository.engine.connect() as waiter:
                waiter.execute(text("SET TRANSACTION READ ONLY"))
                waiter.execute(text("SET LOCAL lock_timeout='200ms'"))
                try:
                    Queue.lock(waiter, key)
                except OperationalError as error:
                    assert getattr(error.orig, "sqlstate", None) == "55P03"
                else:
                    raise AssertionError("canonical training request was not excluded")
            check()
        with repository.engine.connect() as owner:
            owner.execute(text("SET TRANSACTION READ ONLY"))
            owner.execute(text("SET LOCAL statement_timeout='3s'"))
            Queue.lock(owner, key)  # Released after the first context, without reset.
            try:
                with training_guard():
                    raise AssertionError("busy barrier entered")
            except ValueError as error:
                assert str(error) == "ASC_INSTALL_TRAINING_QUIESCENCE_BUSY"
        with training_guard() as check:
            check()  # Both locks were released; no stale maintenance flag remains.
    finally:
        repository.close()
    print(
        json.dumps(
            {
                "canonical_training_lock_excluded": True,
                "busy_barrier_rejected": True,
                "barrier_released_and_reacquired": True,
                "sql_transactions_read_only": True,
                "runtime_stopped": False,
                "training_started": False,
                "queue_resumed": False,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
