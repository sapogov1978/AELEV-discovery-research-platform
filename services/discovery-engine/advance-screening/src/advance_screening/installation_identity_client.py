"""Deliver the canonical control-client layout without touching a provider."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from .events import object_value
from .installation_docker import Docker
from .installation_plan import Plan
from .installation_spire import parameters
from .json_codec import encode

MATERIAL = "advance_screening.installation_material"
TARGET = "/var/lib/aelev-material"


def stage(
    docker: Docker, image: str, role: str, files: dict[str, bytes]
) -> tuple[str, bytes]:
    """Keep the fixed material helper as the only file-delivery implementation."""
    if role not in {
        "spire-control-request",
        "spire-compute-request",
        "spire-control-plan",
        "spire-compute-plan",
        "native-plan",
        "spire-control-bootstrap",
        "spire-compute-bootstrap",
    }:
        raise ValueError("ASC_INSTALL_SPIRE_CLIENT_SCOPE_INVALID")
    volume = docker.volume(role)
    docker.task(
        image_id=image,
        module=MATERIAL,
        arguments=["initialize", "--root", TARGET, "--role", role],
        volumes=[(volume, role, TARGET, False)],
        initialize_root=True,
    )
    payload = encode(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "role": role,
            "files": {
                name: base64.b64encode(raw).decode() for name, raw in files.items()
            },
        }
    )
    docker.task(
        image_id=image,
        module=MATERIAL,
        arguments=["seed", "--root", TARGET],
        payload=payload,
        volumes=[(volume, role, TARGET, False)],
    )
    return volume, payload


def configure_client(plan: Plan, docker: Docker, image: str) -> dict[str, Any]:
    """The caller holds the installation lease; this emits no identity or model ACK."""
    if (
        plan.control.project != docker.project
        or plan.installation_id != docker.installation_id
    ):
        raise ValueError("ASC_INSTALL_SPIRE_CLIENT_SCOPE_INVALID")
    inspected = docker.inspect("image", image)
    if (
        inspected is None
        or inspected.get("Id") != image
        or inspected.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.identity-installation")
        != "2"
    ):
        raise ValueError("ASC_INSTALL_SPIRE_IMAGE_UNCONFIRMED")
    docker.require_idle()
    raw = encode(parameters(plan))
    source, payload = stage(docker, image, "spire-control-plan", {"plan.json": raw})
    target = docker.volume("qwen-client")
    docker.task(
        image_id=image,
        module=MATERIAL,
        arguments=[
            "initialize",
            "--root",
            "/var/lib/aelev-asc-client",
            "--role",
            "qwen-client",
        ],
        volumes=[(target, "qwen-client", "/var/lib/aelev-asc-client", False)],
        initialize_root=True,
    )
    for check in (False, True):
        docker.task(
            image_id=image,
            module="advance_screening.installation_spire",
            arguments=[
                "--plan",
                "/var/lib/aelev-spire-plan/plan.json",
                "--root",
                "/var/lib/aelev-asc-client",
                "--role",
                "control",
                *(["--check"] if check else []),
            ],
            volumes=[
                (source, "spire-control-plan", "/var/lib/aelev-spire-plan", True),
                (target, "qwen-client", "/var/lib/aelev-asc-client", check),
            ],
        )
    verified = object_value(
        json.loads(
            docker.task(
                image_id=image,
                module=MATERIAL,
                arguments=["verify", "--root", TARGET],
                payload=payload,
                volumes=[(source, "spire-control-plan", TARGET, True)],
            )
        )
    )
    if verified.get("ready") is not True:
        raise ValueError("ASC_INSTALL_SPIRE_REQUEST_CHANGED")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "client_volume": target,
        "volume_subpath": "qwen",
        "connection_file": "/run/qwen/connection.json",
        "plan_sha256": hashlib.sha256(raw).hexdigest(),
        "configuration_ready": True,
        "peer_connection_verified": False,
    }
