"""Compile the shipped Metal or container/SPIRE recipes from one owner plan."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from .compute_bootstrap import validate_native_plan
from .compute_selection import validate as validate_selection
from .events import object_value
from .installation_plan import Plan
from .training_protocol import PROFILE

ROOT = Path(__file__).resolve().parents[2]
SERVICES = {
    "advance-screening-compute-" + r
    for r in ("enrollment", "native-plan", "prepare", "runtime")
}
CONTAINER_SERVICES = SERVICES - {"advance-screening-compute-native-plan"}
CONTAINER_NAMES = {
    name: "aelev_discovery_engine_" + name.replace("-", "_") for name in SERVICES
}


def container_selection(plan: Plan, release: dict[str, Any]) -> dict[str, Any]:
    """One exact GPU, no host driver installation or silent backend fallback."""
    from .installation_container_api import gpu_identifier

    if plan.compute.backend not in {"cpu", "cuda"}:
        raise ValueError("ASC_INSTALL_COMPUTE_CONTAINER_SCOPE_INVALID")
    devices: list[str] = []
    if plan.compute.backend == "cuda":
        if set(release) != {"gpu_id"}:
            raise ValueError("ASC_INSTALL_COMPUTE_GPU_REQUIRED")
        devices = [gpu_identifier(release["gpu_id"])]
    elif release or plan.compute.training:
        raise ValueError("ASC_INSTALL_COMPUTE_CPU_TRAINING_UNSUPPORTED")
    return validate_selection(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "backend": plan.compute.backend,
            "devices": devices,
            "training": plan.compute.training,
        }
    )


def native_plan(plan: Plan, release: dict[str, Any]) -> dict[str, Any]:
    """Derive the existing native contract; callers cannot choose another model."""
    if plan.compute.backend != "metal" or set(release) != {
        "engine_digest",
        "backend_port",
    }:
        raise ValueError("ASC_INSTALL_COMPUTE_NATIVE_SCOPE_INVALID")
    lock = object_value(json.loads((ROOT / "model-lock.json").read_bytes()))
    result = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "node_id": str(
            uuid.uuid5(
                uuid.UUID(plan.installation_id), "native-metal:" + plan.compute.project
            )
        ),
        "model_digest": lock["models"][0]["sha256"],
        "engine_digest": release["engine_digest"],
        "backend_port": release["backend_port"],
        "backend": "metal",
        "host_system": "Darwin",
        "training_profile": PROFILE if plan.compute.training else None,
    }
    validate_native_plan(
        result,
        {"owner": "advance-screening", "installation_id": plan.installation_id},
        lock,
    )
    return result


def environment(plan: Plan, release: dict[str, Any] | None = None) -> dict[str, str]:
    value = {
        "AELEV_ASC_COMPUTE_PROJECT": plan.compute.project,
        "AELEV_ASC_COMPUTE_IMAGE": plan.images.compute,
        "AELEV_ASC_INSTALLER_IMAGE": plan.images.installer,
        "AELEV_ASC_COMPUTE_BIND_ADDRESS": plan.compute.bind_address,
        "AELEV_ASC_COMPUTE_PUBLIC_PORT": str(urlsplit(plan.compute.url).port or 443),
        "AELEV_ASC_COMPUTE_STATE_VOLUME": plan.compute.project + "_compute-state",
        "AELEV_ASC_SPIRE_PLAN_VOLUME": plan.compute.project + "_spire-compute-plan",
        "AELEV_ASC_SPIRE_COMPUTE_SVID_VOLUME": plan.agent_project("compute") + "_svid",
        # This placeholder is never mounted: the compiler replaces that one
        # shipped bind with the owned material volume before any Docker action.
        "AELEV_ASC_NATIVE_PLAN": "/installation/generated-native-plan.json",
    }
    if plan.compute.backend != "metal":
        selected = container_selection(plan, release or {})
        if selected["devices"]:
            value["AELEV_ASC_COMPUTE_GPU"] = selected["devices"][0]
    return value


def resolve(plan: Plan, release: dict[str, Any] | None = None) -> dict[str, Any]:
    variables = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }
    variables.update(environment(plan, release))
    command = [
        "docker",
        "--host",
        "unix:///var/run/docker.sock",
        "compose",
        "--project-name",
        plan.compute.project,
        "--env-file",
        os.devnull,
    ]
    filenames = ["compose.compute.yml", "compose.compute.spire.yml"]
    if plan.compute.backend != "cpu":
        filenames.append("compose.compute." + plan.compute.backend + ".yml")
    for filename in filenames:
        command += ["-f", str(ROOT / "deployment" / filename)]
    try:
        result = subprocess.run(
            [*command, "config", "--no-env-resolution", "--format", "json"],
            env=variables,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID") from None
    if result.returncode or len(result.stdout) > 2 * 1024**2:
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
    return object_value(json.loads(result.stdout))


def compile_model(
    resolved: dict[str, Any],
    plan: Plan,
    images: dict[str, str],
    release: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """No second recipe: retain every supported field from canonical Compose."""
    if set(images) != {"installer", "compute"} or any(
        re.fullmatch(r"sha256:[a-f0-9]{64}", v) is None for v in images.values()
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
    model = copy.deepcopy(resolved)
    if (
        set(model) - {"name", "services", "volumes", "networks"}
        or model.get("name") != plan.compute.project
        or set(model.get("services", {}))
        != (SERVICES if plan.compute.backend == "metal" else CONTAINER_SERVICES)
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
    model["name"] = plan.compute.project
    expected = {
        "advance-screening-compute-state": (
            plan.compute.project + "_compute-state",
            "compute-state",
        ),
        "advance-screening-spire-plan": (
            plan.compute.project + "_spire-compute-plan",
            "spire-compute-plan",
        ),
        "advance-screening-spire-compute-svid": (
            plan.agent_project("compute") + "_svid",
            None,
        ),
    }
    if set(model.get("volumes", {})) != set(expected):
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
    for key, (name, _role) in expected.items():
        if model["volumes"][key].get("name") != name:
            raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
        model["volumes"][key] = {"name": name, "external": True}
    if plan.compute.backend == "metal":
        model["volumes"]["advance-screening-native-plan"] = {
            "name": plan.compute.project + "_native-plan",
            "external": True,
        }
    else:
        selected = container_selection(plan, release or {})
        expected_deploy = (
            {
                "resources": {
                    "reservations": {
                        "devices": [
                            {
                                "driver": "nvidia",
                                "device_ids": selected["devices"],
                                "capabilities": ["gpu"],
                            }
                        ]
                    }
                }
            }
            if selected["devices"]
            else None
        )
        for name, service in model["services"].items():
            deploy = service.get("deploy")
            if (
                isinstance(deploy, dict)
                and cast(dict[str, Any], deploy).get("placement") == {}
            ):
                deploy = {
                    key: value
                    for key, value in cast(dict[str, Any], deploy).items()
                    if key != "placement"
                }
            if deploy != (
                expected_deploy
                if name != "advance-screening-compute-enrollment"
                else None
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID")
    for name, raw in model["services"].items():
        service = object_value(raw)
        if (
            service.get("read_only") is not True
            or service.get("cap_drop") != ["ALL"]
            or service.get("privileged")
            or service.get("network_mode") is not None
            or service.get("security_opt") != ["no-new-privileges:true"]
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
        role = name.removeprefix("advance-screening-")
        service["image"] = images[
            "installer" if role == "compute-enrollment" else "compute"
        ]
        service["user"] = "10001:10001"
        service["container_name"] = CONTAINER_NAMES[name]
        registration = service.get("labels", {}).get("io.aelev.recovery.registration")
        if registration is not None and (
            name != "advance-screening-compute-runtime"
            or registration != "unguarded-automatic-v1"
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_RECOVERY_SCOPE_INVALID")
        service["labels"] = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": plan.installation_id,
            "io.aelev.project": plan.compute.project,
            "io.aelev.role": name,
            **(
                {"io.aelev.recovery.registration": registration} if registration else {}
            ),
        }
        for mount in service.get("volumes", []):
            if (
                name == "advance-screening-compute-native-plan"
                and mount.get("target") == "/run/bootstrap/native-plan.json"
            ):
                if (
                    mount.get("type") != "bind"
                    or mount.get("read_only") is not True
                    or mount.get("source") != "/installation/generated-native-plan.json"
                ):
                    raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
                mount.clear()
                mount.update(
                    type="volume",
                    source="advance-screening-native-plan",
                    target="/run/bootstrap",
                    read_only=True,
                )
            elif mount.get("type") != "volume" or mount.get("source") not in expected:
                raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
        service["networks"] = {"access": {}}
    model["networks"] = {
        "access": {"name": plan.compute.project + "_access", "external": True}
    }
    return model
