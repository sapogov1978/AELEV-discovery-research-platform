"""Local signal validation and executor-owned progress, without databases."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from contextlib import AbstractContextManager
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from policy_management import heartbeat, local_health, runtime, schema_release
from policy_management.api import create_app
from policy_management.repository import Repository


@pytest.fixture
def health_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("AELEV_PMS_HEALTH_ROLE", "outbox")

    # Unit fixtures also run on non-Linux hosts. Native /proc is tested below.
    def stable_identity(_pid: int, _tid: int | None = None) -> str:
        return "boot:123"

    monkeypatch.setattr(local_health, "identity", stable_identity)
    return tmp_path


def test_signal_follows_and_leaves_its_executor(health_root: Path) -> None:
    assert not local_health.healthy(root=str(health_root))
    with heartbeat.monitor("outbox", root=str(health_root)):
        assert local_health.healthy(root=str(health_root))
        signal = health_root / "outbox.signal"
        assert signal.stat().st_mode & 0o777 == 0o600
        with heartbeat.operation("kafka"):
            assert b"\nkafka\n" in signal.read_bytes()
            assert local_health.healthy(root=str(health_root))
        assert b"\nloop\n" in signal.read_bytes()
    assert not signal.exists()


@pytest.mark.parametrize("age", [-1, 61, float("nan"), float("inf")])
def test_future_stale_or_invalid_signal_fails(
    health_root: Path, monkeypatch: pytest.MonkeyPatch, age: float
) -> None:
    with heartbeat.monitor("outbox", root=str(health_root)):
        signal = health_root / "outbox.signal"
        fields = signal.read_bytes().split(b"\n")
        fields[7] = repr(local_health.time.monotonic() - age).encode()
        signal.write_bytes(b"\n".join(fields))
        assert not local_health.healthy(root=str(health_root))


@pytest.mark.parametrize(
    "damage", ["role", "pid", "thread", "phase", "mode", "link", "oversize"]
)
def test_damaged_signal_is_rejected(health_root: Path, damage: str) -> None:
    with heartbeat.monitor("outbox", root=str(health_root)):
        signal = health_root / "outbox.signal"
        fields = signal.read_bytes().split(b"\n")
        if damage == "mode":
            signal.chmod(0o644)
        elif damage == "link":
            signal.rename(health_root / "other")
            signal.symlink_to(health_root / "other")
        elif damage == "oversize":
            signal.write_bytes(b"x" * 4097)
        else:
            index = {"role": 1, "pid": 2, "thread": 5, "phase": 6}[damage]
            fields[index] = b"wrong"
            signal.write_bytes(b"\n".join(fields))
        assert not local_health.healthy(root=str(health_root))


def test_unrelated_thread_cannot_refresh_progress(health_root: Path) -> None:
    with heartbeat.monitor("outbox", root=str(health_root)):
        signal = health_root / "outbox.signal"
        before = signal.read_bytes()
        thread = threading.Thread(target=heartbeat.progress)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert signal.read_bytes() == before


def test_failed_write_withdraws_signal(
    health_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with heartbeat.monitor("outbox", root=str(health_root)):
        signal = health_root / "outbox.signal"
        monkeypatch.setattr(heartbeat.time, "monotonic", lambda: 10**12)
        monkeypatch.setattr(heartbeat.tempfile, "mkstemp", Mock(side_effect=OSError))
        heartbeat.progress()
        assert not signal.exists()


def test_scheduled_wait_keeps_the_original_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    monkeypatch.setattr(heartbeat.time, "monotonic", lambda: clock[0])
    progress = Mock()
    monkeypatch.setattr(heartbeat, "progress", progress)

    class Stopped:
        def is_set(self) -> bool:
            return False

        def wait(self, seconds: float) -> bool:
            assert 0 < seconds <= 1
            clock[0] += seconds
            return False

    heartbeat.wait(Stopped(), 3600)  # type: ignore[arg-type]
    assert clock == [3600.0]
    assert progress.call_count == 3601


@pytest.mark.parametrize("role", sorted(local_health.ROLES))
def test_wrong_schema_prevents_any_runtime_start(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    monkeypatch.setattr(sys, "argv", ["pms", role])
    monkeypatch.setattr(runtime, "configure_logging", Mock())
    monkeypatch.setattr(runtime, "configure_telemetry", Mock())
    monkeypatch.setattr(runtime, "validate_telemetry_credentials", Mock())
    repository = Mock()
    repository.ready.side_effect = RuntimeError("PMS_SCHEMA_HEAD_MISMATCH")
    monkeypatch.setattr(runtime, "repository", lambda: repository)
    starts = [
        "run_localization_consumer",
        "run_translation_consumer",
        "run_localization_retry",
        "run_outbox",
        "create_app",
    ]
    for name in starts:
        monkeypatch.setattr(runtime, name, Mock(side_effect=AssertionError(name)))
    with pytest.raises(RuntimeError, match="PMS_SCHEMA_HEAD_MISMATCH"):
        runtime.main()
    repository.ready.assert_called_once_with()


def test_release_is_pinned_to_immutable_migration_files() -> None:
    descriptor = schema_release.release()
    assert descriptor.head == schema_release.SCHEMA_HEAD
    assert len(descriptor.migrations_sha256) == 64


def test_mixed_migration_release_fails_before_ddl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema_release.release.cache_clear()
    script = Mock()
    script.get_heads.return_value = ["wrong"]
    monkeypatch.setattr(schema_release, "ScriptDirectory", Mock(return_value=script))
    try:
        with pytest.raises(RuntimeError, match="PMS_RELEASE_SCHEMA_MISMATCH"):
            schema_release.release()
    finally:
        schema_release.release.cache_clear()


def test_api_progress_is_independent_from_database_readiness(
    health_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_PMS_HEALTH_ROLE", "api")
    original = heartbeat.monitor

    def monitor(role: str) -> AbstractContextManager[None]:
        return original(role, root=str(health_root))

    monkeypatch.setattr(heartbeat, "monitor", monitor)
    repository = Mock()
    repository.ready.side_effect = RuntimeError("database unavailable")
    app = create_app(
        cast(Repository, repository),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="unit-client",
    )
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert local_health.healthy(root=str(health_root))
        assert client.get("/readyz").status_code == 503
        assert local_health.healthy(root=str(health_root))
    assert not local_health.healthy(root=str(health_root))


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="Linux /proc required")
def test_native_probe_is_independent_and_withdraws_after_exit(tmp_path: Path) -> None:
    environment = {**os.environ, "AELEV_PMS_HEALTH_ROLE": "outbox"}
    program = (
        "import os,sys;from policy_management import heartbeat,local_health;"
        "os.environ['AELEV_PMS_HEALTH_ROLE']='outbox';"
        f"context=heartbeat.monitor('outbox',root={str(tmp_path)!r});"
        "context.__enter__();print('ready',flush=True);sys.stdin.readline()"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", program],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "ready"
        check = (
            "import sys;from policy_management import local_health;"
            "assert 'sqlalchemy' not in sys.modules;"
            "assert 'psycopg' not in sys.modules;"
            "assert 'socket' not in sys.modules;"
            f"result=local_health.healthy(root={str(tmp_path)!r});"
            "raise SystemExit(0 if result else 1)"
        )
        assert (
            subprocess.run(
                [sys.executable, "-S", "-c", check], env=environment
            ).returncode
            == 0
        )
        child.terminate()
        child.wait(timeout=10)
        assert (
            subprocess.run(
                [sys.executable, "-S", "-c", check], env=environment
            ).returncode
            == 1
        )
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        if child.stdin is not None:
            child.stdin.close()
        if child.stdout is not None:
            child.stdout.close()
