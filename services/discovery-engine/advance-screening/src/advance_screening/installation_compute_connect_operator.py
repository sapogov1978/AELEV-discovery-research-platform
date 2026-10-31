"""Connect installed control roles to the approved same-owner compute endpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .events import object_value
from .installation_compute_connection import validate_operation
from .installation_docker import Docker
from .installation_operator import observe, operation
from .installation_plan import Plan
from .json_codec import encode


def consumers(docker: Docker, plan: Plan) -> tuple[str, dict[str, str]]:
    """Check each actual reader, including the mounted fallback release digest."""
    fallback: str | None = None
    instances: dict[str, str] = {}
    for role in ("worker", "trainer"):
        identifier = docker.predecessor_id(role)
        row = docker.inspect("container", identifier)
        if (
            row is None
            or row.get("Id") != identifier
            or not isinstance(row.get("Name"), str)
            or not row["Name"].startswith("/")
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_MISSING")
        instances[role] = row["Id"] + ":" + row["Image"] + ":" + row["Name"]
        labels = row.get("Config", {}).get("Labels", {})
        if any(
            labels.get(key) != value
            for key, value in {
                "io.aelev.owner": "advance-screening",
                "io.aelev.installation": plan.installation_id,
                "io.aelev.project": plan.control.project,
                "com.docker.compose.project": plan.control.project,
                "com.docker.compose.service": "advance-screening-" + role,
            }.items()
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_SCOPE_INVALID")
        image = docker.inspect("image", row["Image"])
        if (
            image is None
            or image.get("Id") != row["Image"]
            or image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.compute-binding")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_INCOMPATIBLE")
        mounts = row.get("Mounts", [])
        for target, source in (
            ("/run/qwen", docker.resource_name("qwen-client")),
            ("/run/qwen/svid", plan.agent_project("control") + "_svid"),
            ("/run/model", docker.resource_name("model-release")),
        ):
            matches = [item for item in mounts if item.get("Destination") == target]
            if len(matches) != 1 or any(
                matches[0].get(key) != value
                for key, value in {
                    "Type": "volume",
                    "Name": source,
                    "RW": False,
                }.items()
            ):
                raise ValueError(
                    "ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_MOUNT_INVALID"
                )
        host_mounts = row.get("HostConfig", {}).get("Mounts", [])
        qwen = [item for item in host_mounts if item.get("Target") == "/run/qwen"]
        if len(qwen) != 1 or qwen[0].get("VolumeOptions", {}).get("Subpath") != "qwen":
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_MOUNT_INVALID")
        environment = row["Config"].get("Env", [])
        found: dict[str, str] = {}
        for key in (
            "AELEV_ASC_QWEN_ROOT",
            "AELEV_ASC_MODEL_FILE",
            "AELEV_ASC_MODEL_DIGEST",
            "AELEV_ASC_ENVIRONMENT",
        ):
            values = [
                item.partition("=")[2]
                for item in environment
                if item.partition("=")[0] == key
            ]
            if len(values) != 1:
                raise ValueError(
                    "ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_CONFIGURATION_INVALID"
                )
            found[key] = values[0]
        if (
            found["AELEV_ASC_QWEN_ROOT"] != "/run/qwen"
            or found["AELEV_ASC_MODEL_FILE"] != "/run/model/qwen-review.json"
            or found["AELEV_ASC_ENVIRONMENT"] != plan.environment
            or fallback is not None
            and fallback != found["AELEV_ASC_MODEL_DIGEST"]
        ):
            raise ValueError(
                "ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_CONFIGURATION_INVALID"
            )
        fallback = found["AELEV_ASC_MODEL_DIGEST"]
    return fallback, instances


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if (
        set(value) - {"operation_id"} != {"owner", "schema_version", "action", "plan"}
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("action") != "compute-connect"
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_REQUEST_INVALID")
    if "operation_id" in value:
        validate_operation(value["operation_id"])
    plan = Plan.model_validate(value["plan"])
    if (
        plan.control.project != docker.project
        or plan.installation_id != docker.installation_id
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_SCOPE_INVALID")
    image_id = docker.image(
        plan.images.installer, production=plan.environment == "production"
    )
    image = docker.inspect("image", image_id)
    if (
        image is None
        or image.get("Id") != image_id
        or image.get("Config", {}).get("Labels", {}).get("io.aelev.asc.compute-binding")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_IMAGE_UNCONFIRMED")
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        fallback, instances = consumers(docker, plan)

        def confirm() -> None:
            docker.require_idle()
            if docker.json("info", "--format", "{{json .}}").get(
                "ID"
            ) != daemon_id or consumers(docker, plan) != (fallback, instances):
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMERS_CHANGED")

        def connect() -> dict[str, Any]:
            return object_value(
                json.loads(
                    docker.task(
                        image_id=image_id,
                        module="advance_screening.installation_compute_connection",
                        arguments=["--agent-project", plan.agent_project("control")],
                        network_role="access",
                        routes={
                            host: "host-gateway" for host in plan.host_gateway_aliases
                        },
                        payload=encode(
                            {
                                "owner": "advance-screening",
                                "schema_version": 1,
                                "plan": plan.public(),
                                "daemon_id": daemon_id,
                                "release_digest": fallback,
                                **(
                                    {"operation_id": value["operation_id"]}
                                    if "operation_id" in value
                                    else {}
                                ),
                            }
                        ),
                        volumes=[
                            (
                                docker.resource_name("database"),
                                "database",
                                "/run/secrets/database",
                                True,
                            ),
                            (
                                docker.resource_name("model-release"),
                                "model-release",
                                "/var/lib/aelev-model-release",
                                True,
                            ),
                            (
                                docker.resource_name("qwen-client"),
                                "qwen-client",
                                "/var/lib/aelev-asc-client",
                                False,
                            ),
                            (
                                plan.agent_project("control") + "_svid",
                                "svid",
                                "/var/lib/aelev-asc-client/qwen/svid",
                                True,
                            ),
                        ],
                    )
                )
            )

        result = observe(docker, "compute-connection", connect, confirm)
        confirm()
        if (
            result.get("owner") != "advance-screening"
            or result.get("installation_id") != plan.installation_id
            or result.get("code") != "ASC_INSTALL_COMPUTE_CONNECTION_APPLIED"
            or result.get("binding_applied") is not True
            or any(
                result.get(key) is not False
                for key in ("model_ready", "inference_requested", "queue_resumed")
            )
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_RESULT_INVALID")
        return result
