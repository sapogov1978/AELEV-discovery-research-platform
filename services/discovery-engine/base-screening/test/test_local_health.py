"""Local progress is executor-specific and never depends on live services."""

from __future__ import annotations

import ast
import asyncio
import os
import threading
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from base_screening import health_heartbeat as health
from base_screening import local_health as probe


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(probe.time, "monotonic", lambda: now[0])

    def identity(pid: int, tid: int | None = None) -> str:
        return f"boot:{pid}:{tid}:1"

    monkeypatch.setattr(probe, "identity", identity)
    monkeypatch.setenv("AELEV_BSS_HEALTH_ROLE", "consumer")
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


def test_atomic_signal_and_exit(tmp_path: Path, clock: list[float]) -> None:
    with health.monitor("consumer", root=str(tmp_path)):
        path = tmp_path / "consumer-0.signal"
        assert probe.healthy(root=str(tmp_path))
        assert path.stat().st_mode & 0o777 == 0o600
        assert list(tmp_path.iterdir()) == [path]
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
        (3, b"0001"),
        (4, b"reused-pid"),
        (5, b"0"),
        (5, b"01"),
        (6, b"reused-thread"),
        (7, b"forever"),
        (8, b"nan"),
        (8, b"inf"),
        (8, b"999999999999"),
        (9, b"extra"),
    ],
)
def test_invalid_frames_fail_closed(
    tmp_path: Path, clock: list[float], field: int, value: bytes
) -> None:
    del clock
    with health.monitor("consumer", root=str(tmp_path)):
        path = tmp_path / "consumer-0.signal"
        fields = path.read_bytes().split(b"\n")
        fields[field] = value
        path.write_bytes(b"\n".join(fields))
        assert not probe.healthy(root=str(tmp_path))


@pytest.mark.parametrize("kind", ["missing", "mode", "hardlink", "symlink", "fifo"])
def test_unsafe_files_are_not_health(
    tmp_path: Path, clock: list[float], kind: str
) -> None:
    del clock
    with health.monitor("consumer", root=str(tmp_path)):
        path = tmp_path / "consumer-0.signal"
        if kind == "mode":
            path.chmod(0o644)
        elif kind == "hardlink":
            os.link(path, tmp_path / "copy")
        else:
            raw = path.read_bytes()
            path.unlink()
            if kind == "symlink":
                (tmp_path / "copy").write_bytes(raw)
                path.symlink_to(tmp_path / "copy")
            elif kind == "fifo":
                os.mkfifo(path)
        assert not probe.healthy(root=str(tmp_path))


def test_every_triage_slot_must_progress(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_BSS_HEALTH_ROLE", "triage-worker")
    monkeypatch.setenv("AELEV_BSS_TRIAGE_CONCURRENCY", "2")
    with health.monitor("triage-worker", slot=0, root=str(tmp_path)):
        assert not probe.healthy(root=str(tmp_path))
        other = tmp_path / "triage-worker-1.signal"
        tid = threading.get_native_id() + 1
        other.write_bytes(probe.frame("triage-worker", 1, tid, "loop"))
        other.chmod(0o600)
        assert probe.healthy(root=str(tmp_path))
        clock[0] += 91
        other.write_bytes(probe.frame("triage-worker", 1, tid, "loop"))
        assert not probe.healthy(root=str(tmp_path))
        health.progress()
        assert probe.healthy(root=str(tmp_path))
        other.unlink()
        assert not probe.healthy(root=str(tmp_path))  # Missing slot 1.


def test_one_thread_cannot_certify_two_slots(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    del clock
    monkeypatch.setenv("AELEV_BSS_HEALTH_ROLE", "triage-worker")
    monkeypatch.setenv("AELEV_BSS_TRIAGE_CONCURRENCY", "2")
    with health.monitor("triage-worker", root=str(tmp_path)):
        other = tmp_path / "triage-worker-1.signal"
        other.write_bytes(
            probe.frame("triage-worker", 1, threading.get_native_id(), "loop")
        )
        other.chmod(0o600)
        assert not probe.healthy(root=str(tmp_path))


def test_main_sql_progress_but_background_sampler_cannot_mask_stall(
    tmp_path: Path, clock: list[float]
) -> None:
    engine = create_engine("sqlite://")
    try:
        with health.monitor("consumer", root=str(tmp_path)):
            health.observe_engine(engine)
            before = (tmp_path / "consumer-0.signal").read_bytes()
            clock[0] += 91

            def background() -> None:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                health.progress()

            thread = threading.Thread(target=background)
            thread.start()
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert (tmp_path / "consumer-0.signal").read_bytes() == before
            assert not probe.healthy(root=str(tmp_path))
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            assert probe.healthy(root=str(tmp_path))
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("role", "phase", "window"),
    [
        ("consumer", "kafka", 120),
        ("delivery-worker", "work", 120),
        ("triage-worker", "http", 38),
        ("api", "loop", 30),
    ],
)
def test_bounded_phase_windows(
    tmp_path: Path,
    clock: list[float],
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    phase: str,
    window: int,
) -> None:
    monkeypatch.setenv("AELEV_BSS_HEALTH_ROLE", role)
    monkeypatch.setenv("AELEV_BSS_TRIAGE_CONCURRENCY", "1")
    monkeypatch.setenv("AELEV_BSS_TIMEOUT_SECONDS", "7")
    with health.monitor(role, root=str(tmp_path)), health.operation(phase):
        clock[0] += window
        assert probe.healthy(root=str(tmp_path))
        clock[0] += 0.01
        assert not probe.healthy(root=str(tmp_path))


def test_signal_failure_does_not_become_a_site_or_sql_failure(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    with health.monitor("consumer", root=str(tmp_path)):
        replace = os.replace

        def unavailable(*_args: object) -> None:
            raise PermissionError("isolated marker outage")

        monkeypatch.setattr(health.os, "replace", unavailable)
        clock[0] += 1
        health.progress()
        assert not probe.healthy(root=str(tmp_path))
        monkeypatch.setattr(health.os, "replace", replace)
        clock[0] += 1
        health.progress()
        assert probe.healthy(root=str(tmp_path))


def test_fast_sql_progress_is_coalesced_but_phase_change_is_immediate(
    tmp_path: Path, clock: list[float]
) -> None:
    with health.monitor("consumer", root=str(tmp_path)):
        path = tmp_path / "consumer-0.signal"
        before = path.read_bytes()
        clock[0] += 0.5
        health.progress()
        assert path.read_bytes() == before
        with health.operation("kafka"):
            assert path.read_bytes() != before
            assert path.read_bytes().split(b"\n")[7] == b"kafka"


def test_dead_executor_fails_before_expiry(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    del clock
    with health.monitor("consumer", root=str(tmp_path)):

        def dead(_pid: int, _tid: int | None = None) -> str:
            raise ProcessLookupError

        monkeypatch.setattr(probe, "identity", dead)
        assert not probe.healthy(root=str(tmp_path))


def test_api_heartbeat_is_cancelled_with_event_loop(
    tmp_path: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    del clock
    monkeypatch.setenv("AELEV_BSS_HEALTH_ROLE", "api")

    async def exercise() -> None:
        task = asyncio.create_task(health.api_loop(root=str(tmp_path)))
        await asyncio.sleep(0)
        assert probe.healthy(root=str(tmp_path))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not probe.healthy(root=str(tmp_path))

    asyncio.run(exercise())
