"""Read owner-local progress with python -S; never import the application."""

from __future__ import annotations

import os
import time

ROOT = "/tmp/aelev-base-screening-health"
HEADER = b"aelev:base-screening:progress:1"
ROLES = {
    "api",
    "consumer",
    "outbox-publisher",
    "triage-worker",
    "delivery-worker",
    "snapshot-recovery-worker",
    "policy-projection-consumer",
}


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
            raise ValueError("BSS_HEALTH_FILE_INVALID")
        raw = os.read(descriptor, limit + 1)
        if len(raw) > limit:
            raise ValueError("BSS_HEALTH_FILE_INVALID")
        return raw
    finally:
        os.close(descriptor)


def identity(pid: int, tid: int | None = None) -> str:
    path = f"/proc/{pid}/stat" if tid is None else f"/proc/{pid}/task/{tid}/stat"
    fields = read(path).rsplit(b")", 1)[1].split()
    if fields[0] in {b"Z", b"X", b"x"}:
        raise ValueError("BSS_HEALTH_EXECUTOR_DEAD")
    boot = read("/proc/sys/kernel/random/boot_id", limit=128).strip().decode("ascii")
    return f"{boot}:{fields[19].decode('ascii')}"


def window(role: str, phase: str) -> float:
    if role == "api":
        if phase != "loop":
            raise ValueError("BSS_HEALTH_PHASE_INVALID")
        return 30.0
    if phase == "loop":
        return 90.0  # Includes the already supported poll/idle interval up to 60s.
    if phase in {"work", "kafka"}:
        return 120.0
    if phase == "http" and role == "triage-worker":
        timeout = float(os.environ.get("AELEV_BSS_TIMEOUT_SECONDS", "7"))
        if not 0 < timeout < float("inf"):
            raise ValueError("BSS_HEALTH_TIMEOUT_INVALID")
        return max(30.0, 4 * timeout + 10)
    raise ValueError("BSS_HEALTH_PHASE_INVALID")


def frame(role: str, slot: int, tid: int, phase: str) -> bytes:
    if role not in ROLES or type(slot) is not int or not 0 <= slot < 32:
        raise ValueError("BSS_HEALTH_ROLE_INVALID")
    window(role, phase)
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
        role = os.environ.get("AELEV_BSS_HEALTH_ROLE", "")
        if role not in ROLES:
            return False
        slots = (
            int(os.environ.get("AELEV_BSS_TRIAGE_CONCURRENCY", "1"))
            if role == "triage-worker"
            else 1
        )
        if not 1 <= slots <= 32:
            return False
        executors: set[int] = set()
        process: tuple[int, bytes] | None = None
        for slot in range(slots):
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
            if tid in executors or process is not None and process != (pid, fields[4]):
                return False
            executors.add(tid)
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
                <= window(role, fields[7].decode("ascii"))
            ):
                return False
        return True
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
