"""Host-independent checks of the common compute entry; no driver installation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_container_compute as entry  # noqa: E402
import asc_host_install as native  # noqa: E402

IMAGE = "sha256:" + "a" * 64
GPU = "GPU-12345678-1234-1234-1234-123456789abc"
INSTALLATION = "e0e2c5cc-e232-433f-8b87-41f7fca30917"


def document(backend: str) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": {
            "installation_id": INSTALLATION,
            "environment": "test",
            "control": {"project": "asc-control-fixture"},
            "compute": {"project": "asc-compute-fixture", "backend": backend},
            "images": {"installer": IMAGE},
        },
        "bootstrap_channel": {"private": "not-for-a-receipt"},
        "recovery_image": "aelev/recovery:fixed@sha256:" + "f" * 64,
    }


@pytest.mark.parametrize(
    "system,endpoint",
    [
        ("Windows", "npipe:////./pipe/dockerDesktopLinuxEngine"),
        ("Linux", "unix:///fixture/docker.sock"),
    ],
)
def test_native_local_endpoint_only(
    system: str, endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = Mock(
        side_effect=[
            "desktop-linux",
            json.dumps([{"Endpoints": {"docker": {"Host": endpoint}}}]),
        ]
    )
    monkeypatch.setattr(entry.hardware, "output", output)
    assert entry.local_endpoint("/fixture/docker", system) == endpoint
    assert output.call_count == 2


@pytest.mark.parametrize(
    "endpoint",
    [
        "tcp://remote:2375",
        "ssh://remote",
        "npipe:////./pipe/foreign",
        "unix:///bad\npath",
    ],
)
def test_remote_or_foreign_endpoint_is_rejected_before_daemon_contact(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = Mock(
        side_effect=[
            "foreign",
            json.dumps([{"Endpoints": {"docker": {"Host": endpoint}}}]),
        ]
    )
    monkeypatch.setattr(entry.hardware, "output", output)
    with pytest.raises(ValueError, match="LOCAL_DOCKER_REQUIRED"):
        entry.local_endpoint("/fixture/docker", "Windows")
    assert output.call_count == 2


@pytest.mark.parametrize(
    "backend,system,no_start",
    [("cuda", "Windows", False), ("cuda", "Linux", True), ("cpu", "Linux", True)],
)
def test_container_entry_needs_no_native_compiler_and_keeps_private_invitation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    system: str,
    no_start: bool,
) -> None:
    value = document(backend)
    root = artifacts.owner_root(tmp_path / "own")
    selection = {"backend": backend, "devices": [GPU] if backend == "cuda" else []}
    monkeypatch.setattr(entry.shutil, "which", lambda _: "/fixture/docker")
    monkeypatch.setattr(
        entry, "local_endpoint", lambda *_: "unix:///fixture/docker.sock"
    )
    monkeypatch.setattr(
        entry.hardware,
        "output",
        lambda _: json.dumps({"OSType": "linux", "ID": "fixture-daemon"}),
    )
    client = Mock()
    client.command.return_value = json.dumps(
        {"Config": {"Labels": {"io.aelev.asc.compute-container": "1"}}}
    ).encode()
    monkeypatch.setattr(entry, "RecoveryOperator", Mock(return_value=client))
    monkeypatch.setattr(entry, "selected_image", Mock(return_value=IMAGE))
    actor = Mock()
    actor.stage.return_value = {
        "code": (
            "ASC_INSTALL_COMPUTE_CONTAINER_PREPARED_NOT_STARTED"
            if no_start
            else "ASC_INSTALL_COMPUTE_CONTAINER_STARTED_READINESS_REQUIRED"
        ),
        "installation_id": INSTALLATION,
        "compute_project": "asc-compute-fixture",
        "runtime_started": not no_start,
        "weights_prepared": True,
        "model_ready": False,
        "installation_ready": False,
        "queue_resumed": False,
        "generation": "b" * 64,
    }
    monkeypatch.setattr(entry, "ControlRecovery", Mock(return_value=actor))
    registered = Mock(
        return_value={"registered": True, "automatic": True, "timer_active": True}
    )
    monkeypatch.setattr(entry, "register_recovery", registered)
    compiler = Mock(side_effect=AssertionError("Host compiler must not be used"))
    monkeypatch.setattr(native, "ensure_tools", compiler)
    result = entry.container_install(
        value, root, {"system": system}, selection, no_start=no_start
    )
    body = actor.stage.call_args.args[0]
    assert body["bootstrap_channel"] == value["bootstrap_channel"]
    assert body["release"] == ({"gpu_id": GPU} if backend == "cuda" else {})
    assert body["start"] is (not no_start)
    assert "not-for-a-receipt" not in json.dumps(result)
    assert not list(root.rglob("*invitation*"))
    compiler.assert_not_called()
    assert registered.call_count == (0 if no_start else 1)
    assert result.get("recovery_registered", False) is (not no_start)


def test_metal_uses_the_existing_native_installer_with_same_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "request.json"
    artifacts.save(path, document("metal"))
    monkeypatch.setattr(entry.hardware, "inspect", lambda: {"system": "Darwin"})
    monkeypatch.setattr(
        entry.hardware, "select_backend", lambda *_: {"backend": "metal", "devices": []}
    )
    installed = Mock()
    monkeypatch.setattr(native, "install", installed)
    entry.install(
        argparse.Namespace(
            request=path, root=tmp_path / "own", backend="auto", no_start=True
        )
    )
    args = installed.call_args.args[0]
    assert args.compute_request == path and args.no_start
    assert args.backend == "metal" and args.invitation is None


def test_wrong_approved_backend_cannot_silently_replace_an_image(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="APPROVED_BACKEND_DIFFERS"):
        entry.container_install(
            document("cuda"),
            tmp_path,
            {"system": "Linux"},
            {"backend": "cpu", "devices": []},
            no_start=True,
        )


def test_both_shims_dispatch_compute_without_env_rewrites() -> None:
    root = Path(__file__).resolve().parents[2] / "host-runtime"
    assert '"${1:-}" = compute' in (root / "bootstrap.sh").read_text()
    assert (
        "$InstallerArguments[0] -eq 'compute'" in (root / "bootstrap.ps1").read_text()
    )
    assert all(
        "asc_host_container_compute.py" in (root / name).read_text()
        for name in ("bootstrap.sh", "bootstrap.ps1")
    )


def test_model_only_scope_does_not_adopt_the_control_operator() -> None:
    value = document("cuda")
    selected = entry.scoped_plan(value)
    assert selected["control"]["project"].startswith("asc-compute-op-")
    assert selected["control"]["project"] != value["plan"]["control"]["project"]
    assert entry.scoped_plan(value) == selected
    assert {k: v for k, v in selected.items() if k != "control"} == {
        k: v for k, v in value["plan"].items() if k != "control"
    }
    value["restore_image"] = IMAGE
    assert entry.scoped_plan(value) == value["plan"]
