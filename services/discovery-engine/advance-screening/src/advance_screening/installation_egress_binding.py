"""Prepare only public egress pins and output paths from the frozen owner plan."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import installation_activation as activation
from . import installation_prepared as prepared
from . import installation_workflow as workflow
from .events import object_value
from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_handover import preserve
from .installation_operator import operation


def source_paths(inventory: dict[str, Any], project: str) -> dict[str, str | None]:
    members = [row for row in inventory["containers"] if row["role"] == "worker"]
    if len(members) != 1:
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_SOURCE_INVALID")
    api = [row for row in inventory["containers"] if row["role"] == "api"]
    if len(api) > 1:
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_SOURCE_INVALID")
    result: dict[str, str | None] = {}
    for role, target in (
        ("egress", "/run/secrets/egress"),
        ("egress-status", "/run/egress-status"),
    ):
        # The API consumes the public renewal report; legacy releases may
        # also mount it in the worker. Never infer a host path from a name.
        readers = members if role == "egress" else [*members, *api]
        selected = [
            m for row in readers for m in row["mounts"] if m["target"] == target
        ]
        if (
            not selected
            or any(m.get("read_only") is not True for m in selected)
            or any(
                len([m for m in row["mounts"] if m["target"] == target]) > 1
                for row in readers
            )
            or any(m != selected[0] for m in selected[1:])
        ):
            raise ValueError("ASC_INSTALL_EGRESS_BINDING_SOURCE_INVALID")
        mount = selected[0]
        if mount.get("type") == "bind":
            source = mount.get("source")
            if (
                not isinstance(source, str)
                or not source
                or not (
                    PurePosixPath(source).is_absolute()
                    or PureWindowsPath(source).is_absolute()
                )
                or any(c in source for c in "\r\n\x00")
                or ".." in source.replace("\\", "/").split("/")
            ):
                raise ValueError("ASC_INSTALL_EGRESS_BINDING_SOURCE_INVALID")
            result[role] = source
        elif (
            mount.get("type") == "volume"
            and mount.get("source") == project + "_" + role
        ):
            # An update must reuse its earlier verified native binding, never
            # interpret a daemon volume name as a host directory.
            result[role] = None
        else:
            raise ValueError("ASC_INSTALL_EGRESS_BINDING_SOURCE_INVALID")
    return result


def from_deployment(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Reuse canonical preparation, without model inference or a recovery window."""
    from .installation_activation import public
    from .installation_deployment import request
    from .installation_inventory import discover

    if value.get("action") != "deployment-egress-prepare":
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_REQUEST_INVALID")
    _, deployment, plan = request({**value, "action": "deployment-prepare"})
    if (
        plan.installation_id != docker.installation_id
        or plan.control.project != docker.project
    ):
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_REQUEST_INVALID")
    with operation(docker, daemon_id, root):
        context = reserve_root(
            root / "egress-deployments" / activation.digest(deployment),
            "installer-control",
            plan.installation_id,
        )
        path = context / "preparation.json"
        if path.exists() or path.is_symlink():
            document = public(path)
            selected, _, restore = workflow.request(document)
            if (
                selected.public() != deployment["plan"]
                or restore != deployment["restore_image"]
            ):
                raise ValueError("ASC_INSTALL_EGRESS_BINDING_CONFIGURATION_CHANGED")
        else:
            document = {**deployment, "inventory": discover(docker)}
            preserve(path, document)
        # Freeze source identities before the first child phase. A lost parent
        # receipt resumes those same journals, never rediscovers new sources.
        completion = (
            root
            / "existing-preparation"
            / workflow.digest({**document, "plan": plan.public()})
            / "preparation-result.json"
        )
        if not completion.exists() and not completion.is_symlink():
            workflow.run(document, daemon_id, root, docker=docker)
        return run(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "action": "egress-binding-prepare",
                "preparation": document,
            },
            docker,
            daemon_id,
            root,
        )


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if (
        set(value) != {"owner", "schema_version", "action", "preparation"}
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("action") != "egress-binding-prepare"
    ):
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_REQUEST_INVALID")
    document = object_value(value["preparation"])
    plan, inventory, _ = workflow.request(document)
    with operation(docker, daemon_id, root):
        configuration = prepared.completed(document, docker, daemon_id, root)
        sources = source_paths(inventory, docker.project)
        image = configuration["images"]["installer"]
        description = object_value(
            json.loads(
                docker.task(
                    image_id=image,
                    module="advance_screening.installation_egress_delivery",
                    arguments=[
                        "--describe",
                        "--installation-id",
                        docker.installation_id,
                    ],
                    volumes=[
                        (
                            docker.resource_name("egress"),
                            "egress",
                            "/var/lib/aelev-egress",
                            True,
                        )
                    ],
                )
            )
        )
        if (
            set(description)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "code",
                "identity",
                "ca_sha256",
            }
            or description.get("owner") != "advance-screening"
            or type(description.get("schema_version")) is not int
            or description["schema_version"] != 1
            or description.get("installation_id") != plan.installation_id
            or description.get("code") != "ASC_INSTALL_EGRESS_BINDING_VERIFIED"
            or not isinstance(description.get("identity"), str)
            or not description["identity"].startswith("spiffe://")
            or not isinstance(description.get("ca_sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", description["ca_sha256"]) is None
        ):
            raise ValueError("ASC_INSTALL_EGRESS_BINDING_RESPONSE_INVALID")
        result = {
            **description,
            "code": "ASC_INSTALL_EGRESS_BINDING_PREPARED",
            "project": docker.project,
            "daemon_id": daemon_id,
            "image_id": image,
            "preparation_sha256": activation.digest(document),
            "configuration_sha256": activation.digest(configuration),
            "source_paths": sources,
            "installation_ready": False,
            "queue_resumed": False,
        }
        context = reserve_root(
            root / "egress-bindings" / activation.digest(document),
            "installer-control",
            plan.installation_id,
        )
        # Existing nonempty status state is never reset or assigned a new owner.
        status = docker.volume("egress-status")
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=[
                "initialize",
                "--root",
                "/var/lib/aelev-material",
                "--role",
                "egress-status",
            ],
            volumes=[(status, "egress-status", "/var/lib/aelev-material", False)],
            initialize_root=True,
        )
        if prepared.completed(document, docker, daemon_id, root) != configuration:
            raise ValueError("ASC_INSTALL_EGRESS_BINDING_CONFIGURATION_CHANGED")
        preserve(context / "result.json", result)
        return result
