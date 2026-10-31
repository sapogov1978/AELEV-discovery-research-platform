"""Entrypoints for the independently owned Deep Screening roles."""

from __future__ import annotations

import json
import logging
import sys
from typing import NoReturn

from .api import serve
from .consumer import run as run_consumer
from .publisher import run as run_publisher
from .topics import run as run_topics
from .worker import run as run_worker


def main() -> NoReturn:
    """Dispatch only the exact supported owner-local role."""
    if sys.argv[1:] == ["api"]:
        serve()
        raise AssertionError("server returned unexpectedly")
    if sys.argv[1:] == ["consumer"]:
        run_consumer()
        raise AssertionError("consumer returned unexpectedly")
    if sys.argv[1:] == ["worker"]:
        run_worker()
        raise AssertionError("worker returned unexpectedly")
    if sys.argv[1:] == ["outbox"]:
        run_publisher()
        raise AssertionError("publisher returned unexpectedly")
    if sys.argv[1:] == ["topics"]:
        run_topics()
        raise SystemExit(0)
    logging.getLogger(__name__).error(
        json.dumps(
            {
                "event": "deep_screening_runtime_role_invalid",
                "reason": "DSS_RUNTIME_ROLE_INVALID",
                "requested": sys.argv[1:],
                "processing_active": False,
            }
        )
    )
    raise SystemExit(2)


if __name__ == "__main__":
    main()
