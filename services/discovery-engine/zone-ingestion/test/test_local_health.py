"""Only real executor progress, never a background lease, refreshes liveness."""

from __future__ import annotations

import ast
import asyncio
import contextvars
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from zone_ingestion import health_heartbeat as health
from zone_ingestion import local_health as probe


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def identity(pid: int, tid: int | None = None) -> str:
        return f"boot:{pid}:{tid}:1"

    monkeypatch.setattr(probe, "identity", identity)
    monkeypatch.setenv("AELEV_ZIS_HEALTH_ROLE", "publisher")
    return now


def test_probe_imports_only_os_and_time() -> None:
    tree = ast.parse(Path(probe.__file__).read_text())
    assert {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    } == {"os", "time"}
    assert all(
        n.module == "__future__"
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
    )


def test_atomic_progress_and_exit(tmp_path: Path, clock: list[float]) -> None:
    with health.monitor("publisher", root=str(tmp_path)):
        path = tmp_path / "publisher-0.signal"
        assert path.stat().st_mode & 0o777 == 0o600
        assert list(tmp_path.iterdir()) == [path]
        assert probe.healthy(root=str(tmp_path))
        clock[0] += 91
        assert not probe.healthy(root=str(tmp_path))
        health.progress()
        assert probe.healthy(root=str(tmp_path))
    assert not path.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (0, b"foreign"),
        (1, b"api"),
        (2, b"1"),
        (3, b"0"),
        (3, b"01"),
        (4, b"reused-pid"),
        (5, b"0"),
        (5, b"01"),
        (6, b"reused-thread"),
        (7, b"forever"),
        (8, b"nan"),
        (8, b"inf"),
        (8, b"9999999999"),
        (9, b"extra"),
    ],
)
def test_invalid_signal_fails_closed(
    tmp_path: Path, clock: list[float], field: int, value: bytes
) -> None:
    del clock
    with health.monitor("publisher", root=str(tmp_path)):
        path = tmp_path / "publisher-0.signal"
        fields = path.read_bytes().split(b"\n")
        fields[field] = value
        path.write_bytes(b"\n".join(fields))
        assert not probe.healthy(root=str(tmp_path))


@pytest.mark.parametrize("kind", ["missing", "mode", "hardlink", "symlink", "fifo"])
def test_unsafe_signal_is_not_healthy(
    tmp_path: Path, clock: list[float], kind: str
) -> None:
    del clock
    with health.monitor("publisher", root=str(tmp_path)):
        path = tmp_path / "publisher-0.signal"
        if kind == "mode":
            path.chmod(0o644)
        elif kind == "hardlink":
            os.link(path, tmp_path / "other")
        else:
            raw = path.read_bytes()
            path.unlink()
            if kind == "symlink":
                (tmp_path / "other").write_bytes(raw)
                path.symlink_to(tmp_path / "other")
            elif kind == "fifo":
                os.mkfifo(path)
        assert not probe.healthy(root=str(tmp_path))


def test_every_task_scheduler_and_event_loop_must_progress(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_ZIS_HEALTH_ROLE", "worker")
    monkeypatch.setenv("AELEV_ZIS_WORKERS", "2")
    assert probe.slots("worker") == 4

    def publish(slot: int) -> None:
        path = tmp_path / f"worker-{slot}.signal"
        path.write_bytes(probe.frame("worker", slot, threading.get_native_id(), "loop"))
        path.chmod(0o600)

    for slot in range(4):
        publish(slot)
    assert probe.healthy(root=str(tmp_path))
    clock[0] += 91
    for slot in (0, 1, 3):
        publish(slot)
    assert not probe.healthy(root=str(tmp_path))
    publish(2)
    assert probe.healthy(root=str(tmp_path))
    clock[0] += 31
    assert not probe.healthy(root=str(tmp_path))  # The independent event loop expired.
    publish(0)
    assert probe.healthy(root=str(tmp_path))


def test_background_sql_cannot_refresh_a_stalled_executor(
    tmp_path: Path, clock: list[float]
) -> None:
    engine = create_engine("sqlite://")
    health.observe_engine(engine)
    with health.monitor("publisher", root=str(tmp_path)):
        path = tmp_path / "publisher-0.signal"
        before = path.read_bytes()
        clock[0] += 91

        def lease() -> None:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            health.progress()

        thread = threading.Thread(target=lease)
        thread.start()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert path.read_bytes() == before
        assert not probe.healthy(root=str(tmp_path))
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        assert probe.healthy(root=str(tmp_path))
    engine.dispose()


def test_to_thread_inherits_only_its_own_task_marker(
    tmp_path: Path, clock: list[float]
) -> None:
    async def task() -> None:
        with health.monitor("publisher", root=str(tmp_path)):
            clock[0] += 2
            await asyncio.to_thread(health.progress)
            fields = (tmp_path / "publisher-0.signal").read_bytes().split(b"\n")
            assert int(fields[5]) != threading.get_native_id()

    asyncio.run(task())


def test_cancelled_context_never_recreates_a_withdrawn_signal(
    tmp_path: Path, clock: list[float]
) -> None:
    with health.monitor("publisher", root=str(tmp_path)):
        copied = contextvars.copy_context()
    clock[0] += 5
    copied.run(health.progress)
    assert list(tmp_path.iterdir()) == []


def test_phase_window_is_bounded_and_restored(
    tmp_path: Path, clock: list[float]
) -> None:
    with health.monitor("publisher", root=str(tmp_path)):
        with health.operation():
            clock[0] += 121
            assert probe.healthy(root=str(tmp_path))
            clock[0] += 60
            assert not probe.healthy(root=str(tmp_path))
        assert probe.healthy(root=str(tmp_path))
        assert (tmp_path / "publisher-0.signal").read_bytes().split(b"\n")[7] == b"loop"


@pytest.mark.parametrize("workers", ["0", "9", "-1", "invalid"])
def test_invalid_worker_count_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, workers: str
) -> None:
    monkeypatch.setenv("AELEV_ZIS_HEALTH_ROLE", "worker")
    monkeypatch.setenv("AELEV_ZIS_WORKERS", workers)
    assert not probe.healthy(root=str(tmp_path))
