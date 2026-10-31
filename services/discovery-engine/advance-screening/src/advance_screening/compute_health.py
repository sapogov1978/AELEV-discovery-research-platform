"""Standalone local heartbeat probe: standard library only, no network or SQL."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path


def check(root: Path) -> None:
    paths = [root / name for name in ("launch.json", "status.json")]
    if any(
        path.is_symlink() or not path.is_file() or path.stat().st_size > 65536
        for path in paths
    ):
        raise ValueError("COMPUTE_HEARTBEAT_UNAVAILABLE")
    launch, status = (json.loads(path.read_bytes()) for path in paths)
    age = (
        datetime.now(UTC) - datetime.fromisoformat(status["updated_at"])
    ).total_seconds()
    if (
        launch.get("owner") != "advance-screening"
        or status.get("owner") != "advance-screening"
        or not isinstance(launch.get("run_id"), str)
        or not launch["run_id"]
        or launch["run_id"] != status.get("run_id")
        or status.get("state")
        not in {"STARTING", "READY", "BLOCKED_MEMORY", "TRAINING", "FAILED"}
        or not -5 <= age <= 30
    ):
        raise ValueError("COMPUTE_HEARTBEAT_INVALID")


if __name__ == "__main__":
    try:
        check(Path("/var/lib/aelev-compute/runtime"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        sys.stderr.write("COMPUTE_HEARTBEAT_UNHEALTHY\n")
        raise SystemExit(1) from None
