"""Compile the selected Metal recipe without host binds or hidden env inputs."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_installation_plan import public_plan

from advance_screening import installation_compute_configuration as configuration
from advance_screening.installation_plan import Plan


@pytest.mark.parametrize("profile", ["enrollment", "training.cuda"])
def test_other_shipped_profiles_keep_tmpfs_options_in_one_mount(profile: str) -> None:
    if not shutil.which("docker"):
        pytest.skip("host Docker Compose CLI required")
    environment = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }
    environment.update(configuration.environment(plan()))
    environment.update(
        {
            "AELEV_ASC_INSTALLATION_PROJECT": "asc-enrollment-proof",
            "AELEV_ASC_INSTALLATION_PLAN": "/installation/plan.json",
            "AELEV_ASC_INSTALLATION_BIND_ADDRESS": "127.0.0.1",
            "AELEV_ASC_INSTALLATION_PUBLIC_PORT": "18191",
            "AELEV_ASC_INSTALLATION_OPERATOR_VOLUME": "asc-enrollment-proof_operator",
            "AELEV_ASC_INSTALLATION_CLIENT_VOLUME": "asc-enrollment-proof_client",
            "AELEV_ASC_CUDA_TRAINER_IMAGE": "aelev/trainer:proof",
            "AELEV_ASC_COMPUTE_GPU": "GPU-proof",
        }
    )
    command = ["docker", "compose", "--env-file", os.devnull]
    if profile == "training.cuda":
        command += [
            "--profile",
            "training",
            "-f",
            str(configuration.ROOT / "deployment/compose.compute.yml"),
        ]
    command += [
        "-f",
        str(configuration.ROOT / f"deployment/compose.{profile}.yml"),
        "config",
        "--no-env-resolution",
        "--format",
        "json",
    ]
    result = subprocess.run(
        command, env=environment, capture_output=True, timeout=30, check=True
    )
    services = json.loads(result.stdout)["services"]
    role = (
        "advance-screening-installation-enrollment"
        if profile == "enrollment"
        else "advance-screening-compute-training"
    )
    size = "32m" if profile == "enrollment" else "256m"
    assert services[role]["tmpfs"] == [f"/tmp:size={size},mode=1777"]


def plan() -> Plan:
    value = public_plan()
    value["compute"]["backend"] = "metal"
    value["compute"]["training"] = True
    return Plan.model_validate(value)


def test_native_plan_is_one_canonical_contract_with_stable_node_and_training() -> None:
    value = plan()
    release = {"engine_digest": "a" * 64, "backend_port": 18189}
    first = configuration.native_plan(value, release)
    assert configuration.native_plan(value, release) == first
    assert first["installation_id"] == value.installation_id
    assert first["host_system"] == "Darwin" and first["backend"] == "metal"
    assert first["training_profile"] is not None
    body = value.public()
    body["compute"]["training"] = False
    assert (
        configuration.native_plan(Plan.model_validate(body), release)[
            "training_profile"
        ]
        is None
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"engine_digest": "wrong", "backend_port": 18189},
        {"engine_digest": "a" * 64, "backend_port": True},
        {"engine_digest": "a" * 64, "backend_port": 65536},
        {"engine_digest": "a" * 64, "backend_port": 18189, "model_digest": "b" * 64},
    ],
)
def test_host_cannot_select_another_model_or_invalid_native_identity(
    bad: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        configuration.native_plan(plan(), bad)


def test_real_canonical_compilation_replaces_only_the_generated_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not shutil.which("docker"):
        pytest.skip("host Docker Compose CLI required")
    value = plan()
    monkeypatch.setenv("AELEV_ASC_NATIVE_PLAN", "/foreign/plan.json")
    monkeypatch.setenv("COMPOSE_FILE", "/foreign/compose.yml")
    resolved = configuration.resolve(value)
    original = copy.deepcopy(resolved)
    model = configuration.compile_model(
        resolved,
        value,
        {"installer": "sha256:" + "a" * 64, "compute": "sha256:" + "b" * 64},
    )
    assert resolved == original
    assert set(model["services"]) == configuration.SERVICES
    assert all(v["external"] is True for v in model["volumes"].values())
    for service in model["services"].values():
        assert service["tmpfs"] in (
            ["/tmp:size=32m,mode=1777"],
            ["/tmp:size=64m,mode=1777"],
        )
    assert all(
        m["type"] == "volume" for s in model["services"].values() for m in s["volumes"]
    )
    assert {
        name: service["container_name"] for name, service in model["services"].items()
    } == {name: configuration.CONTAINER_NAMES[name] for name in configuration.SERVICES}
    assert all(
        name.startswith("aelev_") and "-" not in name
        for name in configuration.CONTAINER_NAMES.values()
    )
    runtime = model["services"]["advance-screening-compute-runtime"]
    assert runtime["command"] == ["serve-native"]
    assert int(runtime["mem_limit"]) == 512 * 1024**2
    assert runtime["user"] == "10001:10001"
    assert runtime["restart"] == "on-failure:3"
    assert any(
        p["target"] == 18192 and p["host_ip"] == "127.0.0.1" for p in runtime["ports"]
    )
    mounts = model["services"]["advance-screening-compute-native-plan"]["volumes"]
    assert any(
        m["source"] == "advance-screening-native-plan"
        and m["target"] == "/run/bootstrap"
        and m["read_only"]
        for m in mounts
    )


def test_operator_artifact_contains_tools_and_both_recipe_families() -> None:
    source = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    operator = source.split("FROM backup-helper AS operator-installer\n", 1)[1].split(
        "\nFROM ", 1
    )[0]
    assert 'io.aelev.asc.recovery-handoff="1"' in operator
    assert "COPY deployment ./deployment" in operator
    assert "/usr/local/bin/docker" in operator and "docker-compose" in operator
