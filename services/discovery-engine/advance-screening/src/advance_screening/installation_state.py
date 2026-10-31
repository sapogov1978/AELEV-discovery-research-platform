"""Read exact legacy state-volume identities; never adopt, initialize or copy data."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, cast

from .installation_docker import Docker
from .installation_inventory import ROLES as INSTANCE_ROLES
from .installation_inventory import container

ROLES = {
    "status-data": ("status-publisher", "/var/lib/aelev-status"),
    "telemetry-data": ("telemetry-sender", "/var/lib/delivery"),
}
LABELS = {
    "com.docker.compose.project",
    "com.docker.compose.volume",
    "com.docker.compose.version",
    "com.docker.compose.config-hash",
    "io.aelev.owner",
    "io.aelev.installation",
    "io.aelev.project",
    "io.aelev.role",
}


def metadata(
    record: dict[str, Any], name: str, role: str, installation: str, project: str
) -> dict[str, Any]:
    """Accept local, correctly typed state only; metadata is not a write grant."""
    raw_labels: object = record.get("Labels") or {}
    if not isinstance(raw_labels, dict):
        raise ValueError("ASC_INSTALL_STATE_VOLUME_INVALID")
    labels = cast(dict[str, Any], raw_labels)
    if (
        record.get("Name") != name
        or record.get("Driver") != "local"
        or record.get("Scope") != "local"
        or record.get("Options") not in (None, {})
        or not set(labels) <= LABELS
        or any(
            not isinstance(value, str)
            or len(value) > 256
            or any(c in value for c in "\r\n\x00")
            for value in labels.values()
        )
    ):
        raise ValueError("ASC_INSTALL_STATE_VOLUME_INVALID")
    labels = cast(dict[str, str], labels)
    legacy = (
        labels.get("com.docker.compose.volume") in {role, "advance-screening-" + role}
        and re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,62}", labels.get("com.docker.compose.project", "")
        )
        is not None
    )
    owned = all(
        labels.get("io.aelev." + key) == value
        for key, value in {
            "owner": "advance-screening",
            "installation": installation,
            "project": project,
            "role": role,
        }.items()
    )
    if (
        not (legacy or owned)
        or labels.get("io.aelev.owner", "advance-screening") != "advance-screening"
        or labels.get("io.aelev.installation", installation) != installation
        or labels.get("io.aelev.project", project) != project
        or labels.get("io.aelev.role", role) != role
    ):
        raise ValueError("ASC_INSTALL_STATE_VOLUME_OWNER_MISMATCH")
    created = record.get("CreatedAt")
    if not isinstance(created, str):
        raise ValueError("ASC_INSTALL_STATE_VOLUME_INVALID")
    try:
        stamp = datetime.fromisoformat(created)
    except ValueError:
        raise ValueError("ASC_INSTALL_STATE_VOLUME_INVALID") from None
    if stamp.tzinfo is None:
        raise ValueError("ASC_INSTALL_STATE_VOLUME_INVALID")
    return {
        "name": name,
        "driver": "local",
        "scope": "local",
        "created_at": created,
        "labels": dict(labels),
    }


def capture(docker: Docker, inventory: dict[str, Any]) -> dict[str, Any]:
    """Freeze two solely owned volume references; no journal content is read."""
    members = {row["role"]: row for row in inventory["containers"]}
    result: dict[str, Any] = {}
    for role, (source_role, target) in ROLES.items():
        source = members[source_role]
        mounts = [item for item in source["mounts"] if item["target"] == target]
        if (
            len(mounts) != 1
            or mounts[0]["type"] != "volume"
            or mounts[0]["read_only"] is not False
        ):
            raise ValueError("ASC_INSTALL_STATE_VOLUME_SOURCE_INVALID")
        name = mounts[0]["source"]
        if (
            not isinstance(name, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) is None
        ):
            raise ValueError("ASC_INSTALL_STATE_VOLUME_SOURCE_INVALID")
        record = docker.inspect("volume", name)
        if record is None:
            raise ValueError("ASC_INSTALL_STATE_VOLUME_MISSING")
        value = metadata(record, name, role, docker.installation_id, docker.project)
        if docker.volume_consumers(name) != [source["container_id"]]:
            raise ValueError("ASC_INSTALL_STATE_VOLUME_SHARED")
        again = docker.inspect("volume", name)
        if (
            again is None
            or metadata(again, name, role, docker.installation_id, docker.project)
            != value
        ):
            raise ValueError("ASC_INSTALL_STATE_VOLUME_CHANGED")
        result[role] = {
            **value,
            "source_role": source_role,
            "source_container_id": source["container_id"],
            "target": target,
        }
    if len({value["name"] for value in result.values()}) != 2:
        raise ValueError("ASC_INSTALL_STATE_VOLUME_SHARED")
    return result


def preserve(model: dict[str, Any], bindings: dict[str, Any]) -> None:
    """Reuse frozen physical journals and defer recovery authority to its owner."""
    volumes = bindings.get("state_volumes", {})
    instances = bindings.get("source_instances", {})
    if set(volumes) != set(ROLES) or set(instances) != INSTANCE_ROLES:
        raise ValueError("ASC_INSTALL_STATE_NOT_VERIFIED")
    for role, (source_role, target) in ROLES.items():
        value = volumes[role]
        metadata(
            {
                "Name": value["name"],
                "Driver": value["driver"],
                "Scope": value["scope"],
                "CreatedAt": value["created_at"],
                "Labels": value["labels"],
            },
            value["name"],
            role,
            bindings["installation_id"],
            bindings["source_project"],
        )
        if (
            value["source_role"] != source_role
            or value["source_container_id"] != instances[source_role]["container_id"]
            or value["target"] != target
        ):
            raise ValueError("ASC_INSTALL_STATE_NOT_VERIFIED")
        definition = model["volumes"]["advance-screening-" + role]
        if definition.get("external") is not True:
            raise ValueError("ASC_INSTALL_STATE_NOT_VERIFIED")
        definition["name"] = value["name"]
    if len({value["name"] for value in volumes.values()}) != 2:
        raise ValueError("ASC_INSTALL_STATE_NOT_VERIFIED")
    names: set[str] = set()
    for role, source in instances.items():
        name = source["name"]
        raw_policy: object = source["restart_policy"]
        if not isinstance(raw_policy, dict):
            raise ValueError("ASC_INSTALL_STATE_RECOVERY_INVALID")
        policy = cast(dict[str, Any], raw_policy)
        if (
            not isinstance(name, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,253}", name) is None
            or name in names
            or type(source["restart_count"]) is not int
            or source["restart_count"] < 0
            or set(policy) != {"Name", "MaximumRetryCount"}
            or policy["Name"] not in {"no", "always", "unless-stopped", "on-failure"}
            or type(policy["MaximumRetryCount"]) is not int
            or policy["MaximumRetryCount"] < 0
        ):
            raise ValueError("ASC_INSTALL_STATE_RECOVERY_INVALID")
        names.add(name)
        service = model["services"]["advance-screening-" + role]
        service["container_name"] = name
        # Native counts reset on a new Docker ID. Only recovery.replace may
        # transfer its persistent lifetime budget; never guess a fresh allowance.
        if service.get("restart") != "no":
            raise ValueError("ASC_INSTALL_STATE_RECOVERY_INVALID")
    initializer = "advance-screening-telemetry-data-init"
    model["services"].pop(initializer, None)
    for service in model["services"].values():
        dependencies = service.get("depends_on", {})
        dependencies.pop(initializer, None)


def quiesced(docker: Docker, inventory: dict[str, Any]) -> dict[str, Any]:
    """Require stopped, non-restarting sole writers before a full-volume copy."""
    if (
        inventory.get("owner") != "advance-screening"
        or type(inventory.get("schema_version")) is not int
        or inventory["schema_version"] != 1
        or inventory.get("installation_id") != docker.installation_id
        or inventory.get("source_project") != docker.project
    ):
        raise ValueError("ASC_INSTALL_STATE_BACKUP_SCOPE_INVALID")
    members = inventory["containers"]
    if len(members) != 9 or {value["role"] for value in members} != INSTANCE_ROLES:
        raise ValueError("ASC_INSTALL_STATE_BACKUP_SCOPE_INVALID")
    volumes = capture(docker, inventory)
    indexed = {value["role"]: value for value in members}
    result: dict[str, Any] = {}
    for role, (source_role, _) in ROLES.items():
        previous = indexed[source_role]
        target = {k: previous[k] for k in ("role", "container_id", "image_id")}
        raw = docker.inspect("container", previous["container_id"])
        if raw is None:
            raise ValueError("ASC_INSTALL_STATE_WRITER_MISSING")
        current = container(raw, target, docker.project, stopped=True)
        if any(
            current[key] != previous[key]
            for key in (
                "name",
                "started_at",
                "restart_count",
                "environment",
                "mounts",
                "ports",
            )
        ):
            raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
        finished = raw["State"].get("FinishedAt")
        if (
            not isinstance(finished, str)
            or datetime.fromisoformat(finished).tzinfo is None
            or datetime.fromisoformat(finished)
            <= datetime.fromisoformat(current["started_at"])
        ):
            raise ValueError("ASC_INSTALL_STATE_WRITER_NOT_QUIESCED")
        again = docker.inspect("container", previous["container_id"])
        if (
            again is None
            or container(again, target, docker.project, stopped=True) != current
            or again["State"].get("FinishedAt") != finished
        ):
            raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
        result[role] = {
            **volumes[role],
            "image_id": current["image_id"],
            "started_at": current["started_at"],
            "finished_at": finished,
            "restart_count": current["restart_count"],
            "restart_policy": current["restart_policy"],
        }
    if capture(docker, inventory) != volumes:
        raise ValueError("ASC_INSTALL_STATE_VOLUME_CHANGED")
    return result
