"""Public two-installation models; never read working env or use the daemon."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    not shutil.which("docker"), reason="Compose CLI required"
)


def model(*names: str) -> dict[str, Any]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_"))
    }
    for name in names:
        source = (ROOT / "deployment" / name).read_text()
        for variable in re.findall(r"\$\{([A-Z][A-Z0-9_]*)", source):
            assert variable.startswith("AELEV_ASC_")
            environment[variable] = "fixture-" + variable.lower().removeprefix(
                "aelev_asc_"
            )
    environment.update(
        AELEV_ASC_INSTALLER_IMAGE="aelev/fixture:installer",
        AELEV_ASC_COMPUTE_IMAGE="aelev/fixture:compute",
        AELEV_ASC_COMPUTE_PUBLIC_PORT="18190",
        AELEV_ASC_INSTALLATION_PUBLIC_PORT="18191",
        AELEV_ASC_COMPUTE_BIND_ADDRESS="127.0.0.1",
        AELEV_ASC_INSTALLATION_BIND_ADDRESS="127.0.0.1",
    )
    command = ["docker", "compose", "--profile", "*", "--env-file", os.devnull]
    for name in names:
        command += ["-f", str(ROOT / "deployment" / name)]
    result = subprocess.run(
        [*command, "config", "--no-env-resolution", "--format", "json"],
        env=environment,
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def test_compute_has_no_infrastructure_credentials_or_bootstrap_token_at_runtime() -> (
    None
):
    resolved = model("compose.compute.yml")
    services = resolved["services"]
    assert set(services) == {
        "advance-screening-compute-enrollment",
        "advance-screening-compute-prepare",
        "advance-screening-compute-runtime",
    }
    assert set(services["advance-screening-compute-runtime"]["depends_on"]) == {
        "advance-screening-compute-prepare"
    }
    assert set(services["advance-screening-compute-prepare"]["depends_on"]) == {
        "advance-screening-compute-enrollment"
    }
    runtime = services["advance-screening-compute-runtime"]
    assert len(runtime["volumes"]) == 1
    assert runtime["volumes"][0]["type"] == "volume"
    assert runtime["restart"] == "on-failure:3"
    assert runtime["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-S",
        "/opt/aelev/compute-health.py",
    ]
    for service in services.values():
        assert service["read_only"] is True
        assert service.get("network_mode") != "host"
        assert "docker.sock" not in json.dumps(service)
        assert "postgresql" not in json.dumps(service)
        assert "kafka" not in json.dumps(service)


def test_cuda_is_explicit_and_both_compute_jobs_receive_the_same_gpu_scope() -> None:
    resolved = model("compose.compute.yml", "compose.compute.cuda.yml")
    for name in (
        "advance-screening-compute-prepare",
        "advance-screening-compute-runtime",
    ):
        devices = resolved["services"][name]["deploy"]["resources"]["reservations"][
            "devices"
        ]
        assert devices == [
            {
                "capabilities": ["gpu"],
                "device_ids": ["fixture-compute_gpu"],
                "driver": "nvidia",
            }
        ]


def test_cuda_training_has_the_same_device_and_no_infrastructure_or_docker_access() -> (
    None
):
    resolved = model(
        "compose.compute.yml", "compose.compute.cuda.yml", "compose.training.cuda.yml"
    )
    service = resolved["services"]["advance-screening-compute-training"]
    assert service["profiles"] == ["training"]
    assert service["restart"] == "no"
    assert (
        service["deploy"]["resources"]["reservations"]
        == resolved["services"]["advance-screening-compute-runtime"]["deploy"][
            "resources"
        ]["reservations"]
    )
    assert len(service["volumes"]) == 1
    assert service["volumes"][0]["source"] == "advance-screening-compute-state"
    for forbidden in ("docker.sock", "postgresql", "kafka", "installation-operator"):
        assert forbidden not in json.dumps(service)


def test_control_operator_and_client_configuration_are_separate_volumes() -> None:
    resolved = model("compose.enrollment.yml")
    operator = "advance-screening-installation-operator-state"
    client = "advance-screening-installation-client-state"
    assert set(resolved["volumes"]) == {operator, client}
    assert resolved["volumes"][operator]["name"] != resolved["volumes"][client]["name"]
    service = resolved["services"]["advance-screening-installation-enrollment"]
    assert len(service["volumes"]) == 3
    assert service["volumes"][2]["read_only"] is True
    assert service.get("privileged") is not True
    assert "docker.sock" not in json.dumps(service)


def test_spire_compute_replaces_local_enrollment_and_mounts_only_own_svid() -> None:
    resolved = model("compose.compute.yml", "compose.compute.spire.yml")
    services = resolved["services"]
    enrollment = services["advance-screening-compute-enrollment"]
    assert enrollment["entrypoint"] == [
        "python",
        "-m",
        "advance_screening.installation_spire",
    ]
    assert len(enrollment["volumes"]) == 2
    assert all(volume["type"] == "volume" for volume in enrollment["volumes"])
    runtime = services["advance-screening-compute-runtime"]
    mounts = {volume["target"]: volume for volume in runtime["volumes"]}
    assert mounts["/run/svid"]["read_only"] is True
    assert mounts["/run/svid"]["source"] == "advance-screening-spire-compute-svid"
    for name in (
        "advance-screening-spire-plan",
        "advance-screening-spire-compute-svid",
    ):
        assert resolved["volumes"][name]["external"] is True
    for value in services.values():
        assert "docker.sock" not in json.dumps(value)
        assert "spire-server" not in json.dumps(value)
