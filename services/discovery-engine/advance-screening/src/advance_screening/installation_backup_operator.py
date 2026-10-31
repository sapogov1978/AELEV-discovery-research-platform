"""Invoke the canonical backup journal with only this owner's staged credentials."""

from __future__ import annotations

import json
import re
from typing import Any, cast

from .database_backup_connection import CLIENT
from .installation_backup import generation_fields
from .installation_docker import Docker
from .installation_plan import Plan


def backup(
    docker: Docker,
    plan: Plan,
    image_id: str,
    daemon_id: str,
    *,
    generation: str | None = None,
    preparation: bool = False,
) -> dict[str, Any]:
    """Verify an existing dump before any new attempt; never write the source DB."""
    generation_fields(generation)
    if type(preparation) is not bool or preparation and generation is not None:
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_PROFILE_INVALID")
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
        or (plan.postgresql.database, plan.postgresql.role)
        != ("advance_screening", "advance_screening")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
    ):
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_SCOPE_INVALID")
    image = docker.inspect("image", image_id)
    if (
        image is None
        or image.get("Id") != image_id
        or image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.installation-helper")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
    if (
        generation is not None
        and image["Config"]["Labels"].get("io.aelev.asc.database-generation") != "1"
    ):
        raise ValueError("ASC_INSTALL_DATABASE_GENERATION_HELPER_REQUIRED")
    if (
        preparation
        and image["Config"]["Labels"].get("io.aelev.asc.credential-archives") != "1"
    ):
        raise ValueError("ASC_INSTALL_DATABASE_CREDENTIAL_HELPER_REQUIRED")
    docker.require_idle()
    source = docker.resource_name("database")
    docker.require_owned("volume", source, "database")
    target = docker.volume("database-backup")
    docker.task(
        image_id=image_id,
        module="advance_screening.installation_material",
        initialize_root=True,
        arguments=(
            "initialize",
            "--root",
            "/var/lib/aelev-database-backup",
            "--role",
            "database-backup",
        ),
        volumes=[(target, "database-backup", "/var/lib/aelev-database-backup", False)],
    )
    docker.network(
        "access", internal=False, subnet=plan.networks.access if plan.networks else None
    )
    raw = docker.task(
        image_id=image_id,
        module="advance_screening.installation_backup",
        arguments=(
            "--installation-id",
            docker.installation_id,
            "--project",
            docker.project,
            "--daemon-id",
            daemon_id,
            *(("--generation", generation) if generation is not None else ()),
            *(("--preparation",) if preparation else ()),
        ),
        volumes=[
            (source, "database", "/var/lib/aelev-database", True),
            (target, "database-backup", "/var/lib/aelev-database-backup", False),
        ],
        network_role="access",
        routes=dict.fromkeys(plan.host_gateway_aliases, "host-gateway"),
    )
    report = json.loads(raw)
    if not isinstance(report, dict):
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_RESULT_INVALID")
    result = cast(dict[str, Any], report)
    if (
        set(result)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "client",
            "source_sha256",
            "file",
            "bytes",
            "sha256",
            "restore_verified",
            "runtime_switched",
        }
        | (
            {"generation_sha256", "source_database"}
            if generation is not None
            else set()
        )
        or result.get("owner") != "advance-screening"
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result.get("installation_id") != docker.installation_id
        or result.get("client") != CLIENT
        or result.get("restore_verified") is not False
        or (generation is not None and result.get("generation_sha256") != generation)
        or (
            generation is not None
            and not isinstance(result.get("source_database"), dict)
        )
        or result.get("runtime_switched") is not False
        or result.get("file")
        not in {"snapshot-1.dump", "snapshot-2.dump", "snapshot-3.dump"}
        or type(result.get("bytes")) is not int
        or result["bytes"] <= 5
        or any(
            not isinstance(result.get(key), str)
            or re.fullmatch(r"[a-f0-9]{64}", result[key]) is None
            for key in ("source_sha256", "sha256")
        )
    ):
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_RESULT_INVALID")
    return result
