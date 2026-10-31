"""Ephemeral local presence projection and standard-library-only role probe."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from time import monotonic
from typing import cast

from .health_signal import HEADER, MAX_AGE, ROLES, frame
from .health_signal import ROOT as SIGNAL_ROOT
from .health_signal import read as read_signal

ROOT = Path(SIGNAL_ROOT)


def process_identity(pid: int) -> str:
    """Bind a marker to a live Linux process incarnation, not a reusable PID."""
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    if fields[0] in {"Z", "X", "x"}:
        raise ValueError("ASC_HEALTH_PROCESS_DEAD")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return f"{boot}:{pid}:{fields[19]}"


def publish(role: str, worker_id: str, heartbeat_at: float) -> None:
    """Publish from the role's confirmed progress source, never from a probe."""
    if role != os.environ.get("AELEV_ASC_HEALTH_ROLE"):
        return
    if role not in ROLES:
        raise ValueError("ASC_HEALTH_ROLE_INVALID")
    pid = os.getpid()
    identity = process_identity(pid)
    value = {
        "version": 1,
        "owner": "advance-screening",
        "role": role,
        "worker_id": worker_id,
        "pid": pid,
        "process_identity": identity,
        "heartbeat_at": heartbeat_at,
    }
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{role}-", dir=ROOT)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream)
        # Rebuildable tmpfs signal, not a durable journal: no disk fsync.
        temporary.replace(ROOT / f"{role}.json")
    finally:
        temporary.unlink(missing_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{role}-", dir=ROOT)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(frame(role, worker_id, pid, identity, heartbeat_at))
        temporary.replace(ROOT / f"{role}.signal")
    finally:
        temporary.unlink(missing_ok=True)


def healthy() -> bool:
    try:
        role = os.environ.get("AELEV_ASC_HEALTH_ROLE", "")
        if role not in ROLES:
            return False
        with (ROOT / f"{role}.json").open() as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            return False
        decoded: object = json.loads(raw)
        if not isinstance(decoded, dict):
            return False
        value = cast(dict[str, object], decoded)
        pid, timestamp = value.get("pid"), value.get("heartbeat_at")
        if (
            value.get("version") != 1
            or value.get("owner") != "advance-screening"
            or value.get("role") != role
            or not isinstance(value.get("worker_id"), str)
            or not value["worker_id"]
            or type(pid) is not int
            or pid <= 0
            or not isinstance(timestamp, int | float)
            or isinstance(timestamp, bool)
            or not math.isfinite(timestamp)
            or not 0 <= monotonic() - timestamp <= MAX_AGE
        ):
            return False
        return value.get("process_identity") == process_identity(pid)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        return False


def withdraw(role: str, worker_id: str) -> None:
    """Never remove the marker of another worker/process incarnation."""
    if role not in ROLES:
        return
    path = ROOT / f"{role}.json"
    try:
        value: dict[str, object] = json.loads(path.read_text())
        if (
            value.get("worker_id") == worker_id
            and value.get("pid") == os.getpid()
            and value.get("process_identity") == process_identity(os.getpid())
        ):
            path.unlink(missing_ok=True)
            signal = ROOT / f"{role}.signal"
            if signal.exists() and not signal.is_symlink():
                fields = read_signal(str(signal), owned=True).split(b"\n")
                if (
                    len(fields) == 7
                    and fields[0] == HEADER
                    and fields[1] == role.encode("ascii")
                    and fields[2] == worker_id.encode("ascii")
                    and fields[3] == str(os.getpid()).encode()
                    and fields[4] == str(value["process_identity"]).encode("ascii")
                ):
                    signal.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        pass  # The absent, dead or stale marker already fails closed.


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
