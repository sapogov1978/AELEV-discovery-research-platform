"""Compile the same Metal prepare/runtime profiles without deployment secrets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("import_existing", [False, True])
def test_metal_weights_prepare_and_source_scope(import_existing: bool) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
    }
    environment.update(
        {
            "AELEV_ASC_COMPUTE_PROJECT": "asc-weights-config-fixture",
            "AELEV_ASC_INSTALLER_IMAGE": "fixture/installer:fixed",
            "AELEV_ASC_COMPUTE_IMAGE": "fixture/compute:fixed",
            "AELEV_ASC_COMPUTE_STATE_VOLUME": "asc-weights-config-fixture",
            "AELEV_ASC_COMPUTE_BIND_ADDRESS": "127.0.0.1",
            "AELEV_ASC_COMPUTE_PUBLIC_PORT": "18190",
            "AELEV_ASC_NATIVE_PLAN": str(ROOT / "model-lock.json"),
            "AELEV_ASC_NATIVE_WEIGHTS_SOURCE": str(ROOT / "model-lock.json"),
        }
    )
    command = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "-f",
        "deployment/compose.compute.yml",
        "-f",
        "deployment/compose.compute.metal.yml",
    ]
    if import_existing:
        command += ["-f", "deployment/compose.compute.metal.import.yml"]
    command += ["config", "--format", "json"]
    compiled = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(compiled.stdout)["services"]
    prepare = services["advance-screening-compute-prepare"]
    assert int(prepare["mem_limit"]) == 1024**3
    assert prepare["command"] == (
        ["prepare-native", "--weights-source", "/run/bootstrap/base-model.gguf"]
        if import_existing
        else ["prepare-native"]
    )
    assert "advance-screening-compute-native-plan" in prepare["depends_on"]
    sources = [mount for mount in prepare["volumes"] if mount["type"] == "bind"]
    if import_existing:
        assert len(sources) == 1
        assert sources[0]["read_only"] is True
        assert sources[0]["target"] == "/run/bootstrap/base-model.gguf"
        # Compose omits a false bind flag in its normalized JSON. The source
        # still declares it explicitly; an emitted true must remain rejected.
        assert sources[0]["bind"].get("create_host_path", False) is False
        assert (
            "bind: {create_host_path: false}"
            in (ROOT / "deployment/compose.compute.metal.import.yml").read_text()
        )
    else:
        assert sources == []
    runtime = services["advance-screening-compute-runtime"]
    assert runtime["command"] == ["serve-native"]
    assert int(runtime["mem_limit"]) == 512 * 1024**2
    assert all(mount["type"] == "volume" for mount in runtime["volumes"])
    assert any(
        port["target"] == 18192 and port["host_ip"] == "127.0.0.1"
        for port in runtime["ports"]
    )
