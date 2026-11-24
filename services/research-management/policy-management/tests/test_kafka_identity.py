"""Portable filesystem/crypto checks for the reused PMS owner handoff."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment/prepare_kafka_identity.py"
spec = importlib.util.spec_from_file_location("pms_kafka_identity", SCRIPT)
assert spec is not None and spec.loader is not None
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


@pytest.fixture()
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Portable execution proves bytes/modes/replay. Root's native deployment
    # separately proves published target UID/GID10001; do not claim it from this.
    assert subject.UID == subject.GID == 10001
    monkeypatch.setattr(subject, "UID", os.getuid())
    monkeypatch.setattr(subject, "GID", os.getgid())
    root = tmp_path / "source"
    root.mkdir()
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=owner-fixture",
            "-keyout",
            str(root / "client.key"),
            "-out",
            str(root / "client.crt"),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    shutil.copyfile(root / "client.crt", root / "ca.crt")
    return root


def test_three_files_preserved_with_explicit_renewal_report_and_lock(
    source: Path, tmp_path: Path
) -> None:
    target = tmp_path / "target"
    assert (
        subject.prepare(source, target, "runtime", "owner-report.json")["state"]
        == "PREPARED"
    )
    assert target.stat().st_mode & 0o777 == 0o700
    for name in subject.FILES:
        assert (target / name).read_bytes() == (source / name).read_bytes()
        assert (target / name).stat().st_mode & 0o777 == 0o600
    (target / "owner-report.json").write_text("{}")
    (target / ".owner-report.json.lock").touch()
    (target / "owner-report.json").chmod(0o600)
    (target / ".owner-report.json.lock").chmod(0o600)
    before = {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in target.iterdir()
    }
    assert (
        subject.prepare(source, target, "runtime", "owner-report.json")["state"]
        == "PRESERVED"
    )
    assert before == {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in target.iterdir()
    }
    (target / "foreign").touch()
    with pytest.raises(ValueError, match="FOREIGN_OR_PARTIAL"):
        subject.prepare(source, target, "runtime", "owner-report.json")


def test_changed_key_and_exposed_target_are_not_repaired(
    source: Path, tmp_path: Path
) -> None:
    target = tmp_path / "target"
    subject.prepare(source, target, "admin")
    (target / "client.key").chmod(0o640)
    before = (target / "client.key").read_bytes()
    with pytest.raises(ValueError, match="PERMISSIONS_CHANGED"):
        subject.prepare(source, target, "admin")
    assert (target / "client.key").read_bytes() == before
    assert (target / "client.key").stat().st_mode & 0o777 == 0o640


def test_source_link_is_rejected_before_target(source: Path, tmp_path: Path) -> None:
    original = source / "client.key"
    saved = source / "original.key"
    original.rename(saved)
    original.symlink_to(saved)
    target = tmp_path / "target"
    with pytest.raises((OSError, ValueError)):
        subject.prepare(source, target, "admin")
    assert not target.exists()


def test_delivery_volume_scope_is_existing_binding_not_compose_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = tmp_path.resolve() / "binding.json"
    value = {
        "schema_version": 2,
        "consumer_owner": "policy-management",
        "installation_id": "owner-pms",
        "project": "owner-pms",
        "docker": "/usr/bin/true",
        "docker_endpoint": "unix:///fixture",
        "daemon_id": "d7fbf16b-a6a9-4c05-83b5-0d272f5e1514",
        "image": "sha256:" + "a" * 64,
        "destinations": [
            {
                "id": "runtime-leaf",
                "volume": "owner-pms_tls",
                "role": "tls",
                "file": "client.crt",
            }
        ],
        "report": {
            "volume": "owner-pms_tls",
            "role": "tls",
            "file": "declared-report.json",
        },
    }
    binding.write_text(json.dumps(value))
    labels = {
        "io.aelev.owner": "policy-management",
        "io.aelev.installation": "owner-pms",
        "io.aelev.role": "tls",
    }
    calls = []

    def run(arguments: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        if "info" in arguments:
            output = "d7fbf16b-a6a9-4c05-83b5-0d272f5e1514"
        elif "inspect" in arguments:
            output = json.dumps(
                [
                    {
                        "Name": "owner-pms_tls",
                        "Driver": "local",
                        "Scope": "local",
                        "Options": None,
                        "Labels": labels,
                    }
                ]
            )
        else:
            output = "owner-pms_tls"
        return subprocess.CompletedProcess(arguments, 0, output, "")

    monkeypatch.setattr(subject.subprocess, "run", run)
    assert subject.ensure_volume(binding, "owner-pms_tls") == "declared-report.json"
    assert all("create" not in call for call in calls)
    labels["com.docker.compose.project"] = "foreign"
    with pytest.raises(ValueError, match="SCOPE_CHANGED"):
        subject.ensure_volume(binding, "owner-pms_tls")
