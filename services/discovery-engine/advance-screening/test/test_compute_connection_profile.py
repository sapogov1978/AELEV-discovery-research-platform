"""Connection profiles change network scope only, never create helper runtimes."""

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

from advance_screening.installation_configuration import environment
from advance_screening.installation_plan import Plan

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    not shutil.which("docker"), reason="Compose CLI required"
)


def resolved(profile: str) -> subprocess.CompletedProcess[str]:
    settings = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "DOCKER_", "VITE_"))
    }
    settings["AELEV_ASC_COMPUTE_CONNECTION_PROFILE"] = profile
    return subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "*",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=settings,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("profile", ["local", "remote"])
def test_only_declared_compute_networks_are_added(profile: str) -> None:
    result = resolved(profile)
    assert result.returncode == 0, result.stderr
    model: dict[str, Any] = json.loads(result.stdout)
    services = model["services"]
    assert not any(name.endswith("-connection") for name in services)
    expected = {
        "advance-screening-trainer": {
            "advance-screening-data",
            "advance-screening-telemetry",
        },
        "advance-screening-worker": {
            "advance-screening-data",
            "advance-screening-telemetry",
            "advance-screening-egress",
        },
    }
    for role, networks in expected.items():
        if profile == "remote":
            networks.add("advance-screening-compute-access")
        assert set(services[role]["networks"]) == networks
        assert "advance-screening-events" not in services[role]["networks"]
    assert ("advance-screening-compute-access" in model["networks"]) == (
        profile == "remote"
    )


def test_role_images_mounts_limits_and_commands_do_not_change() -> None:
    local = json.loads(resolved("local").stdout)
    remote = json.loads(resolved("remote").stdout)
    baseline = copy.deepcopy(local)
    assert set(local["services"]) == set(remote["services"])
    for name, service in remote["services"].items():
        if name in {"advance-screening-worker", "advance-screening-trainer"}:
            del service["networks"]["advance-screening-compute-access"]
        assert service == local["services"][name]
    assert local == baseline


def test_unknown_profile_fails_before_any_daemon_action() -> None:
    result = resolved("not-admitted")
    assert result.returncode != 0


def test_distributed_plan_selects_remote_without_a_working_env() -> None:
    values = environment(Plan.model_validate(public_plan()))
    assert values["AELEV_ASC_COMPUTE_CONNECTION_PROFILE"] == "remote"


def test_operator_and_test_images_include_both_recipe_parents() -> None:
    source = (ROOT / "Dockerfile").read_text()
    for stage in ("operator-installer", "test"):
        selected = source.split(" AS " + stage + "\n", 1)[1].split("\nFROM ", 1)[0]
        assert "compose.compute-local.yml" in selected
        assert "compose.compute-remote.yml" in selected
