"""Observe an already started model; never restart it or admit a deployment."""

from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_installation_state as configuration
import asc_host_model_observation as observation
import asc_host_model_transfer as transfer
import asc_host_runtime as runtime
from asc_host_recovery import require

WAIT_SECONDS = 1800
POLL_SECONDS = 2


def report(state: str, elapsed: float) -> None:
    """Emit only bounded public progress, never a configuration or error body."""
    sys.stderr.write(
        json.dumps(
            {
                "owner": "advance-screening",
                "code": "ASC_INSTALL_MODEL_WAITING",
                "state": state,
                "waited_seconds": int(elapsed),
                "installation_ready": False,
                "queue_resumed": False,
            },
            sort_keys=True,
        )
        + "\n"
    )
    sys.stderr.flush()


def until_ready(root: Path) -> None:
    """Wait at most 30 minutes, then require the unchanged full mTLS gate.

    The enclosing control lease and all previous holds remain owned by the
    caller. An old status file, live PID alone or HTTP alone grants no stop
    authority. Interrupted observation resumes the same durable transfer.
    """
    root = artifacts.owner_root(root, read_only=True)
    require(transfer.started(root), "ASC_INSTALL_MODEL_WAIT_NOT_STARTED")
    operation = configuration.selected(root)
    require(operation is not None, "ASC_INSTALL_MODEL_WAIT_NOT_STARTED")
    assert operation is not None
    _, _, target = configuration.load(operation, root)
    candidate = configuration.object_value(json.loads(target))
    beginning = time.monotonic()
    deadline = beginning + WAIT_SECONDS
    last: str | None = None
    reported = beginning - 60
    while True:
        require(
            configuration.selected(root) == operation
            and configuration.current(root) == target
            and transfer.started(root),
            "ASC_INSTALL_MODEL_WAIT_CONFIGURATION_CHANGED",
        )
        # This checks the actual launchd registration against the exact
        # installed definition; neither a lock nor a status file proves life.
        pid, _ = observation.registered(root, candidate)
        try:
            status = configuration.object_value(
                json.loads(artifacts.read_private(root / "status.json"))
            )
        except FileNotFoundError:
            status: dict[str, Any] = {}
        except (OSError, ValueError, TypeError):
            raise ValueError("ASC_INSTALL_MODEL_HOST_REPORT_INVALID") from None
        state = "STARTING"
        if status.get("supervisor_pid") == pid:
            require(
                status.get("owner") == "advance-screening"
                and status.get("backend") == candidate["selection"]["backend"]
                and status.get("model_digest") == candidate["model_digest"]
                and status.get("engine_digest") == candidate["binary_digest"]
                and status.get("adapter_digest") == candidate.get("adapter_digest"),
                "ASC_INSTALL_MODEL_HOST_IDENTITY_CHANGED",
            )
            state = status.get("state", "")
            require(
                isinstance(state, str)
                and state
                in {
                    "STARTING",
                    "BLOCKED_MEMORY",
                    "WAITING_NATIVE_BRIDGE",
                    "READY",
                    "FAILED",
                    "STOPPED",
                },
                "ASC_INSTALL_MODEL_HOST_REPORT_INVALID",
            )
            if state in {"FAILED", "STOPPED"}:
                raise ValueError("ASC_INSTALL_MODEL_HOST_" + state)
            try:
                stamp = datetime.fromisoformat(status["updated_at"])
                fresh = (
                    stamp.tzinfo is not None
                    and -5 <= (datetime.now(UTC) - stamp).total_seconds() <= 30
                )
            except (ValueError, TypeError, KeyError):
                raise ValueError("ASC_INSTALL_MODEL_HOST_REPORT_INVALID") from None
            if fresh and state == "READY" and runtime.ready(candidate):
                require(
                    configuration.current(root) == target,
                    "ASC_INSTALL_MODEL_WAIT_CONFIGURATION_CHANGED",
                )
                return
            if not fresh:
                state = "REPORT_STALE"
        now = time.monotonic()
        if last != state or now - reported >= 60:
            report(state, now - beginning)
            last, reported = state, now
        require(now < deadline, "ASC_INSTALL_MODEL_WAIT_EXPIRED")
        time.sleep(min(POLL_SECONDS, deadline - now))
