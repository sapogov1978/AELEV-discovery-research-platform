"""Read owner-local progress with python -S, without SQL or network clients."""

from __future__ import annotations

import os
import time

ROOT = "/tmp/aelev-zone-ingestion-health"
HEADER = b"aelev:zone-ingestion:progress:1"
ROLES = {"api", "worker", "publisher", "temporary-zone-consumer"}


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
            raise ValueError("ZIS_HEALTH_FILE_INVALID")
        raw = os.read(descriptor, limit + 1)
        if len(raw) > limit:
            raise ValueError("ZIS_HEALTH_FILE_INVALID")
        return raw
    finally:
        os.close(descriptor)


def identity(pid: int, tid: int | None = None) -> str:
    path = f"/proc/{pid}/stat" if tid is None else f"/proc/{pid}/task/{tid}/stat"
    fields = read(path).rsplit(b")", 1)[1].split()
    if fields[0] in {b"Z", b"X", b"x"}:
        raise ValueError("ZIS_HEALTH_EXECUTOR_DEAD")
    boot = read("/proc/sys/kernel/random/boot_id", limit=128).strip().decode("ascii")
    return f"{boot}:{fields[19].decode('ascii')}"


def slots(role: str) -> int:
    if role not in ROLES:
        raise ValueError("ZIS_HEALTH_ROLE_INVALID")
    if role != "worker":
        return 1
    workers = int(os.environ.get("AELEV_ZIS_WORKERS", "4"))
    if not 1 <= workers <= 8:
        raise ValueError("ZIS_HEALTH_WORKERS_INVALID")
    return workers + 2  # Event loop, acquisition tasks and metadata scheduler.


def window(role: str, slot: int, phase: str) -> float:
    if not 0 <= slot < slots(role):
        raise ValueError("ZIS_HEALTH_SLOT_INVALID")
    if role == "api" or role == "worker" and slot == 0:
        if phase != "loop":
            raise ValueError("ZIS_HEALTH_PHASE_INVALID")
        return 30.0
    if phase == "loop":
        return 90.0  # The existing scheduler/poll delay is at most 60 seconds.
    if phase == "work":
        return 180.0
    if phase == "kafka" and role in {"publisher", "temporary-zone-consumer"}:
        return 120.0
    if phase == "http" and role == "worker":
        timeout = float(os.environ.get("AELEV_ZIS_CZDS_TIMEOUT_SECONDS", "120"))
        if not 0 < timeout < float("inf"):
            raise ValueError("ZIS_HEALTH_TIMEOUT_INVALID")
        return max(30.0, 2 * timeout + 10)
    raise ValueError("ZIS_HEALTH_PHASE_INVALID")


def frame(role: str, slot: int, tid: int, phase: str) -> bytes:
    window(role, slot, phase)
    pid = os.getpid()
    return b"\n".join(
        (
            HEADER,
            role.encode(),
            str(slot).encode(),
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
    try:
        role = os.environ.get("AELEV_ZIS_HEALTH_ROLE", "")
        process: tuple[int, bytes] | None = None
        for slot in range(slots(role)):
            fields = read(f"{root}/{role}-{slot}.signal", owned=True).split(b"\n")
            if (
                len(fields) != 10
                or fields[0] != HEADER
                or fields[1] != role.encode()
                or fields[2] != str(slot).encode()
                or fields[-1] != b""
                or any(b"\0" in part or b"\r" in part for part in fields)
            ):
                return False
            pid, tid = int(fields[3]), int(fields[5])
            if process is not None and process != (pid, fields[4]):
                return False
            process = (pid, fields[4])
            if (
                pid <= 0
                or tid <= 0
                or str(pid).encode() != fields[3]
                or str(tid).encode() != fields[5]
                or fields[4].decode("ascii") != identity(pid)
                or fields[6].decode("ascii") != identity(pid, tid)
                or not 0
                <= time.monotonic() - float(fields[8])
                <= window(role, slot, fields[7].decode("ascii"))
            ):
                return False
        return True
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
