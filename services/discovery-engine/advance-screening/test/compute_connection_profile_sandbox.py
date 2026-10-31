"""Compile both shipped parents inside an isolated actual operator image."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from advance_screening.installation_configuration import control_model, environment
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import resolve


def main() -> None:
    signal.alarm(90)
    plan = Plan.model_validate(json.loads(sys.stdin.read()))
    entry = Path("/opt/aelev/compose.yml").read_text()
    assert "include:" in entry and "AELEV_ASC_DEPLOYMENT_COMPOSE_FILE" in entry
    assert Path("/opt/aelev/compose.source.yml").is_file()
    remote = resolve(plan)
    worker = remote["services"]["advance-screening-worker"]
    trainer = remote["services"]["advance-screening-trainer"]
    assert "advance-screening-compute-access" in worker["networks"]
    assert "advance-screening-compute-access" in trainer["networks"]
    assert "advance-screening-events" not in worker["networks"]
    assert "advance-screening-events" not in trainer["networks"]
    assert not any(name.endswith("-connection") for name in remote["services"])
    compiled = control_model(remote, plan, {})
    assert all(
        mount["type"] == "volume"
        for role in compiled["services"].values()
        for mount in role.get("volumes", [])
    )

    # The legacy local graph must also resolve from the same packaged files,
    # without a working .env, daemon socket, outside mounts or network access.
    import os

    settings = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }
    settings.update(environment(plan))
    settings["AELEV_ASC_COMPUTE_CONNECTION_PROFILE"] = "local"
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--profile",
            "*",
            "-f",
            "/opt/aelev/compose.yml",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        env=settings,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    local: dict[str, Any] = json.loads(result.stdout)
    assert "advance-screening-compute-access" not in local["networks"]
    assert not Path("/var/run/docker.sock").exists()
    assert not Path("/run/secrets").exists()
    print(
        json.dumps(
            {
                "status": "COMPUTE_PROFILES_PACKAGED_AND_COMPILED",
                "compiled_services": len(local["services"]),
                "network_access": False,
                "daemon_access": False,
                "working_data_accessed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
