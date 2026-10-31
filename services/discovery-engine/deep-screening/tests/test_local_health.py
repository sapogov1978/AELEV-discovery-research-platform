"""The Deep Screening recovery probe reads only bounded local progress."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from deep_screening import health_heartbeat, local_health


def test_progress_is_healthy_only_while_fresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AELEV_DSS_HEALTH_ROLE", "consumer")
    monkeypatch.setattr(local_health, "ROOT", str(tmp_path))

    def identity(_pid: int) -> str:
        return "boot:1"

    monkeypatch.setattr(local_health, "identity", identity)
    clock = [100.0]
    monkeypatch.setattr(local_health.time, "monotonic", lambda: clock[0])

    with health_heartbeat.monitor("consumer"):
        assert local_health.healthy(root=str(tmp_path))
        signal = tmp_path / "consumer.signal"
        assert signal.stat().st_mode & 0o777 == 0o600
        clock[0] += local_health.WINDOWS["loop"] + 1
        assert not local_health.healthy(root=str(tmp_path))
    assert not signal.exists()


def test_probe_rejects_symlink(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AELEV_DSS_HEALTH_ROLE", "outbox")
    target = tmp_path / "target"
    target.write_bytes(b"invalid")
    os.chmod(target, 0o600)
    (tmp_path / "outbox.signal").symlink_to(target)
    assert not local_health.healthy(root=str(tmp_path))
