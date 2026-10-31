"""Read bounded local progress with Python -S, without application imports."""

from __future__ import annotations

import os
import time

ROOT = "/tmp/aelev-policy-management-health"
HEADER = b"aelev:policy-management:progress:1"
ROLES = {
    "api",
    "localization-consumer",
    "translation-consumer",
    "localization-retry",
    "outbox",
}


def read(path: str, *, owned: bool = False) -> bytes:
    """Reject links, special files, oversized records and foreign ownership."""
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
            raise ValueError("PMS_HEALTH_FILE_INVALID")
        raw = os.read(descriptor, 4097)
        if len(raw) > 4096:
            raise ValueError("PMS_HEALTH_FILE_INVALID")
        return raw
    finally:
        os.close(descriptor)


def identity(pid: int, tid: int | None = None) -> str:
    """Identify one live process or thread incarnation, not only its PID."""
    path = f"/proc/{pid}/stat" if tid is None else f"/proc/{pid}/task/{tid}/stat"
    fields = read(path).rsplit(b")", 1)[1].split()
    if fields[0] in {b"Z", b"X", b"x"}:
        raise ValueError("PMS_HEALTH_EXECUTOR_DEAD")
    boot = read("/proc/sys/kernel/random/boot_id").strip().decode("ascii")
    return f"{boot}:{fields[19].decode('ascii')}"


def window(role: str, phase: str) -> float:
    """Bound normal polling and actual work; dependencies are not liveness."""
    if role not in ROLES:
        raise ValueError("PMS_HEALTH_ROLE_INVALID")
    if role == "api":
        if phase != "loop":
            raise ValueError("PMS_HEALTH_PHASE_INVALID")
        return 30.0
    if phase == "loop":
        return 60.0
    if phase == "work":
        return 180.0
    if phase == "kafka" and role != "localization-retry":
        return 60.0
    raise ValueError("PMS_HEALTH_PHASE_INVALID")


def frame(role: str, tid: int, phase: str) -> bytes:
    """Encode progress written only by the executor that made it."""
    window(role, phase)
    pid = os.getpid()
    return b"\n".join(
        (
            HEADER,
            role.encode(),
            str(pid).encode(),
            identity(pid).encode(),
            str(tid).encode(),
            identity(pid, tid).encode(),
            phase.encode(),
            repr(time.monotonic()).encode(),
            b"",
        )
    )


def healthy(*, root: str = ROOT) -> bool:
    """Fail closed on missing, stale, forged or dead-executor progress."""
    try:
        role = os.environ.get("AELEV_PMS_HEALTH_ROLE", "")
        if role not in ROLES:
            return False
        fields = read(f"{root}/{role}.signal", owned=True).split(b"\n")
        if (
            len(fields) != 9
            or fields[0] != HEADER
            or fields[1] != role.encode()
            or fields[-1] != b""
            or any(b"\0" in part or b"\r" in part for part in fields)
        ):
            return False
        pid, tid = int(fields[2]), int(fields[4])
        return (
            pid > 0
            and tid > 0
            and str(pid).encode() == fields[2]
            and str(tid).encode() == fields[4]
            and fields[3].decode("ascii") == identity(pid)
            and fields[5].decode("ascii") == identity(pid, tid)
            and 0
            <= time.monotonic() - float(fields[7])
            <= window(role, fields[6].decode("ascii"))
        )
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
