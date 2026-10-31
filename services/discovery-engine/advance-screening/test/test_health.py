"""A probe reads committed local presence, never the application or database."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from advance_screening import health


@pytest.fixture
def marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(health, "ROOT", tmp_path)
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "worker")

    def identity(pid: int) -> str:
        return f"live:{pid}"

    monkeypatch.setattr(health, "process_identity", identity)
    monkeypatch.setattr(health, "monotonic", lambda: 100.0)
    health.publish("worker", "worker-one", 100.0)
    return tmp_path / "worker.json"


def test_fresh_presence_is_healthy_without_database_configuration(marker: Path) -> None:
    assert health.healthy()
    assert set(marker.parent.iterdir()) == {marker, marker.with_suffix(".signal")}


@pytest.mark.parametrize(
    "age,expected", [(0, True), (30, True), (30.001, False), (-1, False)]
)
def test_only_fresh_nonfuture_presence_is_healthy(
    marker: Path, monkeypatch: pytest.MonkeyPatch, age: float, expected: bool
) -> None:
    monkeypatch.setattr(health, "monotonic", lambda: 100.0 + age)
    assert health.healthy() is expected


@pytest.mark.parametrize(
    "patch",
    [
        {"owner": "other"},
        {"role": "consumer"},
        {"version": 2},
        {"worker_id": ""},
        {"pid": -1},
        {"pid": True},
        {"heartbeat_at": True},
        {"heartbeat_at": "100"},
        {"heartbeat_at": float("nan")},
        {"heartbeat_at": float("inf")},
        {"process_identity": "previous-incarnation"},
    ],
)
def test_invalid_or_reused_process_marker_fails_closed(
    marker: Path, patch: dict[str, object]
) -> None:
    value = json.loads(marker.read_text())
    value.update(patch)
    marker.write_text(json.dumps(value))
    assert not health.healthy()


@pytest.mark.parametrize("body", ["", "{", "[]", "null", "x" * 4097])
def test_corrupt_or_partial_marker_fails_closed(marker: Path, body: str) -> None:
    marker.write_text(body)
    assert not health.healthy()


def test_missing_marker_and_unknown_role_fail_closed(
    marker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker.unlink()
    assert not health.healthy()
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "../worker")
    assert not health.healthy()


def test_dead_process_fails_closed(
    marker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(_pid: int) -> str:
        raise ProcessLookupError()

    monkeypatch.setattr(health, "process_identity", gone)
    assert not health.healthy()


def test_shutdown_removes_only_own_marker(marker: Path) -> None:
    health.withdraw("worker", "another-worker")
    assert marker.exists()
    health.withdraw("worker", "worker-one")
    assert not marker.exists()
    assert not marker.with_suffix(".signal").exists()


def test_probe_starts_with_no_site_packages_or_application_imports() -> None:
    source = (
        "import sys; from advance_screening.health import healthy; healthy(); "
        "assert not any(n.split('.')[0] in {'sqlalchemy','psycopg','fastapi',"
        "'numpy','opentelemetry'} for n in sys.modules)"
    )
    environment = dict(
        os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")
    )
    subprocess.run([sys.executable, "-S", "-c", source], env=environment, check=True)
    environment["AELEV_ASC_MODE"] = "SERVICE"
    result = subprocess.run(
        [sys.executable, "-S", "-m", "advance_screening.runtime", "health"],
        env=environment,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1  # Missing local marker, not an import/DB error.
    assert result.stderr == b""


def test_local_projection_follows_database_commit(
    marker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening import worker

    repository = Mock()
    transaction = MagicMock()
    repository.engine.begin.return_value = transaction
    publish = Mock()
    monkeypatch.setattr(worker, "publish", publish)

    def committed(*_args: object) -> None:
        publish.assert_not_called()

    transaction.__exit__.side_effect = committed
    worker.presence(repository, "worker", "worker-one")
    publish.assert_called_once()
    publish.reset_mock()
    transaction.__exit__.side_effect = RuntimeError("commit failed")
    with pytest.raises(RuntimeError, match="commit failed"):
        worker.presence(repository, "worker", "worker-one")
    publish.assert_not_called()


def test_slow_commit_does_not_make_an_old_heartbeat_fresh(
    marker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening import worker

    repository = Mock()
    transaction = MagicMock()
    repository.engine.begin.return_value = transaction
    monkeypatch.setattr(worker, "monotonic", lambda: 100.0)
    monkeypatch.setattr(health, "monotonic", lambda: 131.0)
    worker.presence(repository, "worker", "worker-one")
    assert not health.healthy()
    assert marker.with_suffix(".signal").read_bytes().split(b"\n")[5] == b"100.0"


def test_process_identity_uses_start_time_not_just_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def read(path: Path) -> str:
        if path.name == "boot_id":
            return "boot-one\n"
        return "42 (name with spaces) " + " ".join(["S"] + ["0"] * 18 + ["1234"])

    monkeypatch.setattr(Path, "read_text", read)
    assert health.process_identity(42) == "boot-one:42:1234"
