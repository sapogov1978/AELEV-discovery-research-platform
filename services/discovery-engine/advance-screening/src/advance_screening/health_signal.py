"""Minimal local role probe: only os/time, no JSON, application or network imports."""

from __future__ import annotations

import os
import time

ROOT = "/tmp/aelev-advance-screening-health"
ROLES = frozenset(
    {"api", "consumer", "worker", "outbox", "durable-delivery", "trainer"}
)
MAX_AGE = 30.0
HEADER = b"aelev:advance-screening:health:1"


def frame(
    role: str, worker_id: str, pid: int, identity: str, timestamp: float
) -> bytes:
    """One bounded projection of the exact same confirmed heartbeat as diagnostics."""
    if role not in ROLES or type(pid) is not int or pid <= 0:
        raise ValueError("ASC_HEALTH_SIGNAL_INVALID")
    values = [
        HEADER,
        role.encode("ascii"),
        worker_id.encode("ascii"),
        str(pid).encode(),
        identity.encode("ascii"),
        repr(timestamp).encode(),
    ]
    if any(
        not value or len(value) > 512 or any(c in value for c in (b"\r", b"\n", b"\0"))
        for value in values
    ):
        raise ValueError("ASC_HEALTH_SIGNAL_INVALID")
    return b"\n".join(values) + b"\n"


def read(path: str, *, owned: bool = False, limit: int = 4096) -> bytes:
    """Bounded regular-file read, never follow a final link or block on a FIFO."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (
            info.st_mode & 0o170000 != 0o100000
            or owned
            and (
                info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o777 != 0o600
            )
        ):
            raise ValueError("ASC_HEALTH_SIGNAL_INVALID")
        raw = os.read(descriptor, limit + 1)
        if len(raw) > limit:
            raise ValueError("ASC_HEALTH_SIGNAL_INVALID")
        return raw
    finally:
        os.close(descriptor)


def process_identity(pid: int) -> str:
    fields = read(f"/proc/{pid}/stat").rsplit(b")", 1)[1].split()
    if fields[0] in {b"Z", b"X", b"x"}:
        raise ValueError("ASC_HEALTH_PROCESS_DEAD")
    boot = read("/proc/sys/kernel/random/boot_id", limit=128).strip().decode("ascii")
    return f"{boot}:{pid}:{fields[19].decode('ascii')}"


def healthy(*, root: str = ROOT) -> bool:
    try:
        role = os.environ.get("AELEV_ASC_HEALTH_ROLE", "")
        if role not in ROLES:
            return False
        fields = read(root + "/" + role + ".signal", owned=True).split(b"\n")
        if (
            len(fields) != 7
            or fields[0] != HEADER
            or fields[-1] != b""
            or any(b"\0" in value or b"\r" in value for value in fields)
        ):
            return False
        if fields[1].decode("ascii") != role or not 0 < len(fields[2]) <= 512:
            return False
        fields[2].decode("ascii")
        pid = int(fields[3])
        if (
            pid <= 0
            or str(pid).encode() != fields[3]
            or not 0 <= time.monotonic() - float(fields[5]) <= MAX_AGE
        ):
            return False
        return fields[4].decode("ascii") == process_identity(pid)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
