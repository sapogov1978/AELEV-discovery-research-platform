"""Read one owner-local progress signal without importing SQL or network clients."""

from __future__ import annotations

import os
import time

ROOT = "/tmp/aelev-deep-screening-health"
HEADER = b"aelev:deep-screening:progress:1"
ROLES = {"consumer", "worker", "outbox"}
WINDOWS = {"loop": 15.0, "database": 60.0, "kafka": 45.0, "work": 360.0}


def read(path: str, *, owned: bool = False, limit: int = 4096) -> bytes:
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
            raise ValueError("DSS_HEALTH_FILE_INVALID")
        raw = os.read(descriptor, limit + 1)
        if len(raw) > limit:
            raise ValueError("DSS_HEALTH_FILE_INVALID")
        return raw
    finally:
        os.close(descriptor)


def identity(pid: int) -> str:
    fields = read(f"/proc/{pid}/stat").rsplit(b")", 1)[1].split()
    if fields[0] in {b"Z", b"X", b"x"}:
        raise ValueError("DSS_HEALTH_PROCESS_DEAD")
    boot = read("/proc/sys/kernel/random/boot_id", limit=128).strip().decode("ascii")
    return f"{boot}:{fields[19].decode('ascii')}"


def frame(role: str, phase: str) -> bytes:
    if role not in ROLES or phase not in WINDOWS:
        raise ValueError("DSS_HEALTH_FRAME_INVALID")
    pid = os.getpid()
    return b"\n".join(
        (
            HEADER,
            role.encode(),
            str(pid).encode(),
            identity(pid).encode(),
            phase.encode(),
            repr(time.monotonic()).encode(),
            b"",
        )
    )


def healthy(*, root: str = ROOT) -> bool:
    try:
        role = os.environ.get("AELEV_DSS_HEALTH_ROLE", "")
        if role not in ROLES:
            return False
        fields = read(f"{root}/{role}.signal", owned=True).split(b"\n")
        if (
            len(fields) != 7
            or fields[0] != HEADER
            or fields[1] != role.encode()
            or fields[-1] != b""
            or any(b"\0" in part or b"\r" in part for part in fields)
        ):
            return False
        pid = int(fields[2])
        phase = fields[4].decode("ascii")
        return (
            pid > 0
            and str(pid).encode() == fields[2]
            and fields[3].decode("ascii") == identity(pid)
            and 0 <= time.monotonic() - float(fields[5]) <= WINDOWS[phase]
        )
    except (OSError, ValueError, TypeError, IndexError, OverflowError, KeyError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
