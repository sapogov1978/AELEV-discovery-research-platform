"""Start one new exact compute facade without adopting or restarting old roles."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, cast

from . import installation_container_api as api
from .events import object_value
from .installation_docker import Docker
from .installation_journal import Journal
from .installation_material import existing
from .json_codec import encode

SERVICE = "advance-screening-compute-runtime"


def start(
    docker: Docker, daemon: str, root: Path, recipe: dict[str, Any], generation: str
) -> dict[str, Any]:
    service = object_value(recipe["services"][SERVICE])
    raw_recipe = encode(recipe)
    path = root / "compute.compose.json"
    if existing(path, 0o600) != raw_recipe:
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_CHANGED")
    line = docker.compute_recipe_hash(path).decode().strip()
    match = re.fullmatch(SERVICE + r" ([a-f0-9]{64})", line)
    if match is None:
        raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_CHANGED")
    labels = {
        **service["labels"],
        "io.aelev.deployment": generation,
        "com.docker.compose.project": docker.project,
        "com.docker.compose.service": SERVICE,
        "com.docker.compose.config-hash": match[1],
    }
    spec = api.specification(service, recipe, labels=labels, compute=True)
    journal = Journal(
        root / "runtime",
        installation_id=docker.installation_id,
        role="compute",
        project=docker.project,
        daemon_id=daemon,
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "generation": generation,
            "recipe_sha256": hashlib.sha256(raw_recipe).hexdigest(),
        },
    )

    def inspect() -> dict[str, Any] | None:
        if (
            existing(path, 0o600) != raw_recipe
            or docker.json("info", "--format", "{{json .}}").get("ID") != daemon
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_CHANGED")
        value = docker.inspect("container", service["container_name"])
        if value is None:
            return None
        if not any(r["phase"] == "configuration" for r in journal.records):
            raise ValueError("ASC_INSTALL_COMPUTE_EXISTING_RUNTIME_PRESERVED")
        image = docker.inspect("image", service["image"])
        if image is None or image.get("Id") != service["image"]:
            raise ValueError("ASC_INSTALL_COMPUTE_IMAGE_UNCONFIRMED")
        base = image["Config"]
        config, host = value["Config"], value["HostConfig"]
        actual_env = dict(
            item.split("=", 1) for item in cast(list[str], config.get("Env") or [])
        )
        expected_env = dict(
            item.split("=", 1) for item in cast(list[str], base.get("Env") or [])
        )
        expected_env.update(service.get("environment") or {})
        expected_mounts = sorted(
            (m["Source"], m["Target"], m["ReadOnly"])
            for m in spec["HostConfig"]["Mounts"]
        )
        actual_mounts = sorted(
            (m.get("Name"), m["Destination"], not m["RW"])
            for m in value.get("Mounts", [])
        )
        recovered_policy = (
            config.get("Labels", {}).get("io.aelev.recovery.registration")
            == "unguarded-automatic-v1"
            and host.get("RestartPolicy") == {"Name": "no", "MaximumRetryCount": 0}
            and any(
                r["phase"] == "runtime" and r["result"] == "COMPLETE"
                for r in journal.records
            )
        )
        if (
            value.get("Name") != "/" + service["container_name"]
            or value.get("Image") != service["image"]
            or re.fullmatch(r"[a-f0-9]{64}", value.get("Id", "")) is None
            or config.get("Labels") != {**base.get("Labels", {}), **labels}
            or actual_env != expected_env
            or actual_mounts != expected_mounts
            or any(m.get("Type") != "volume" for m in value.get("Mounts", []))
            or config.get("Entrypoint")
            != spec.get("Entrypoint", base.get("Entrypoint"))
            or config.get("Cmd") != spec.get("Cmd", base.get("Cmd"))
            or config.get("User") != spec.get("User", base.get("User", ""))
            or config.get("WorkingDir")
            != spec.get("WorkingDir", base.get("WorkingDir", ""))
            or config.get("Healthcheck")
            != spec.get("Healthcheck", base.get("Healthcheck"))
            or config.get("StopTimeout")
            != spec.get("StopTimeout", base.get("StopTimeout"))
            or config.get("StopSignal")
            != spec.get("StopSignal", base.get("StopSignal"))
            or host.get("Privileged") is not False
            or host.get("ReadonlyRootfs") is not True
            or host.get("CapAdd")
            or host.get("Binds")
            or host.get("Devices")
            or (host.get("DeviceRequests") or [])
            != spec["HostConfig"].get("DeviceRequests", [])
            or host.get("PidMode") not in (None, "")
            or host.get("IpcMode") not in (None, "private")
            or (host.get("GroupAdd") or []) != spec["HostConfig"].get("GroupAdd", [])
            or (host.get("ExtraHosts") or [])
            != spec["HostConfig"].get("ExtraHosts", [])
            or host.get("NanoCpus", 0) != spec["HostConfig"].get("NanoCpus", 0)
            or host.get("Init") != spec["HostConfig"].get("Init")
            or any(
                host.get(k) != spec["HostConfig"].get(k)
                for k in (
                    "CapDrop",
                    "SecurityOpt",
                    "PortBindings",
                    "Tmpfs",
                    "Memory",
                    "PidsLimit",
                    "NetworkMode",
                )
            )
            or not (
                host.get("RestartPolicy") == spec["HostConfig"]["RestartPolicy"]
                or recovered_policy
            )
            or set(value.get("NetworkSettings", {}).get("Networks", {}))
            != (set(spec["NetworkingConfig"]["EndpointsConfig"]) or {"none"})
            or type(value.get("RestartCount")) is not int
            or value["RestartCount"] < 0
            or value["RestartCount"] > 3
            and not recovered_policy
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_RUNTIME_CHANGED")
        return value

    with journal.exclusive():

        def configured() -> bool:
            return inspect() is not None

        def create(_operation: str) -> None:
            api.create(
                service["container_name"],
                spec,
                docker.project,
                docker.installation_id,
                compute=True,
            )

        journal.perform(
            "configuration", apply=create, verify=configured, repeat_safe=False
        )

        def running() -> bool:
            value = inspect()
            if value is None:
                return False
            known = any(r["phase"] == "runtime" for r in journal.records)
            if not known and value["State"].get("Status") != "created":
                raise ValueError("ASC_INSTALL_COMPUTE_UNOWNED_START")
            return known and value["State"].get("Running") is True

        def first_start(_operation: str) -> None:
            value = inspect()
            if (
                value is None
                or value["State"].get("Status") != "created"
                or value["RestartCount"] != 0
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_UNOWNED_START")
            docker.first_start(
                value["Id"], "compute-runtime", service["image"], generation
            )

        journal.perform("runtime", apply=first_start, verify=running, repeat_safe=False)
        value = inspect()
        if value is None or value["State"].get("Running") is not True:
            raise ValueError("ASC_INSTALL_COMPUTE_RUNTIME_NOT_RUNNING")
        return {
            "id": value["Id"],
            "name": service["container_name"],
            "image": value["Image"],
            "config_hash": match[1],
            "runtime_started": True,
            "model_ready": False,
        }
