"""Minimal probe retains the same freshness, ownership and incarnation barriers."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from advance_screening import health_signal as signal


@pytest.fixture
def marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "worker")
    monkeypatch.setattr(signal.time, "monotonic", lambda: 100.0)

    def identity(pid: int) -> str:
        return f"boot:{pid}:123"

    monkeypatch.setattr(signal, "process_identity", identity)
    path = tmp_path / "worker.signal"
    path.write_bytes(signal.frame("worker", "worker-one", 42, "boot:42:123", 100.0))
    path.chmod(0o600)
    return path


def test_valid_signal_has_no_other_runtime_dependencies(marker: Path) -> None:
    assert signal.healthy(root=str(marker.parent))
    environment = dict(
        os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")
    )
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import sys; import advance_screening.health_signal; "
            "assert not any(name in sys.modules for name in "
            "('json','pathlib','tempfile','socket','sqlalchemy','fastapi','httpx'))",
        ],
        check=False,
        capture_output=True,
        env=environment,
    )
    assert result.returncode == 0 and result.stderr == b""


@pytest.mark.parametrize(
    "index,value",
    [
        (0, b"other-owner"),
        (1, b"api"),
        (2, b""),
        (2, b"bad\0worker"),
        (3, b"True"),
        (3, b"0"),
        (3, b"+42"),
        (3, b"7"),
        (4, b"boot:42:old"),
        (5, b"nan"),
        (5, b"inf"),
        (5, b"-inf"),
        (5, b"69.9"),
        (5, b"101"),
    ],
)
def test_corrupt_foreign_stale_or_reused_marker_fails_closed(
    marker: Path, index: int, value: bytes
) -> None:
    fields = marker.read_bytes().split(b"\n")
    fields[index] = value
    marker.write_bytes(b"\n".join(fields))
    assert not signal.healthy(root=str(marker.parent))


@pytest.mark.parametrize(
    "defect", ["missing", "symlink", "hardlink", "public", "fifo", "large", "partial"]
)
def test_unsafe_or_partial_file_is_not_a_heartbeat(marker: Path, defect: str) -> None:
    raw = marker.read_bytes()
    marker.unlink()
    other = marker.parent / "preserved"
    other.write_bytes(raw)
    other.chmod(0o600)
    if defect == "symlink":
        marker.symlink_to(other)
    elif defect == "hardlink":
        os.link(other, marker)
    elif defect == "fifo":
        os.mkfifo(marker, 0o600)
    elif defect != "missing":
        marker.write_bytes(
            b"x" * 4097
            if defect == "large"
            else raw[:-1]
            if defect == "partial"
            else raw
        )
        marker.chmod(0o644 if defect == "public" else 0o600)
    assert not signal.healthy(root=str(marker.parent))
    assert other.read_bytes() == raw


@pytest.mark.parametrize("role", sorted(signal.ROLES))
def test_every_supported_role_uses_its_own_signal(
    marker: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", role)
    path = marker.parent / (role + ".signal")
    path.write_bytes(signal.frame(role, "owned-worker", 42, "boot:42:123", 100.0))
    path.chmod(0o600)
    assert signal.healthy(root=str(marker.parent))


def test_unknown_role_cannot_select_an_arbitrary_path(
    marker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "../worker")
    assert not signal.healthy(root=str(marker.parent))


@pytest.mark.parametrize(
    "age,expected", [(0, True), (30, True), (30.001, False), (-1, False)]
)
def test_exact_freshness_boundary_is_unchanged(
    marker: Path,
    monkeypatch: pytest.MonkeyPatch,
    age: float,
    expected: bool,
) -> None:
    monkeypatch.setattr(signal.time, "monotonic", lambda: 100.0 + age)
    assert signal.healthy(root=str(marker.parent)) is expected


@pytest.mark.parametrize("state", [b"S", b"Z"])
def test_kernel_identity_uses_boot_and_start_time_not_reusable_pid(
    monkeypatch: pytest.MonkeyPatch,
    state: bytes,
) -> None:
    def read(path: str, *, owned: bool = False, limit: int = 4096) -> bytes:
        del owned, limit
        if path.endswith("boot_id"):
            return b"boot-one\n"
        return b"42 (name with spaces) " + b" ".join([state] + [b"0"] * 18 + [b"1234"])

    monkeypatch.setattr(signal, "read", read)
    if state == b"Z":
        with pytest.raises(ValueError, match="PROCESS_DEAD"):
            signal.process_identity(42)
    else:
        assert signal.process_identity(42) == "boot-one:42:1234"
