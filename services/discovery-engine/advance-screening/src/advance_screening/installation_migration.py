"""Durable credential staging for an existing installation; no writer handoff."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, cast

from .installation_docker import Docker
from .installation_files import atomic
from .installation_inventory import collect
from .installation_journal import Journal, load, reason
from .installation_migration_material import HELPER, TARGET, transfer
from .installation_operator import operation
from .installation_tls_staging import issuer_inputs
from .json_codec import encode


class Migration:
    """Reconcile the frozen predecessor and exact byte copies before completion."""

    def __init__(
        self,
        docker: Docker,
        journal: Journal,
        inventory: dict[str, Any],
        image: str,
        *,
        refresh_tls: bool = False,
        tls_issuers: dict[str, dict[str, str]] | None = None,
    ) -> None:
        if (
            inventory.get("owner") != "advance-screening"
            or inventory.get("installation_id") != docker.installation_id
            or inventory.get("source_project") != docker.project
            or journal.binding["installation_id"] != docker.installation_id
            or journal.binding["project"] != docker.project
            or journal.binding["role"] != "control"
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_SCOPE_INVALID")
        self.docker = docker
        self.journal = journal
        self.inventory = inventory
        self.image = image
        self.refresh_tls = refresh_tls
        self.tls_issuers = issuer_inputs(tls_issuers or {})
        if self.tls_issuers and not refresh_tls:
            raise ValueError("ASC_INSTALL_TLS_STAGING_HELPER_REQUIRED")
        self.report = journal.root / "material-migration.json"
        members = cast(list[dict[str, Any]], inventory["containers"])
        if len(members) != 9 or len({v["role"] for v in members}) != 9:
            raise ValueError("ASC_INSTALL_MIGRATION_REPLICATED_ROLE_REQUIRES_PLAN")
        self.members = {member["role"]: member for member in members}
        self.request = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "project": docker.project,
            "targets": [
                {k: m[k] for k in ("role", "container_id", "image_id")} for m in members
            ],
        }
        self.roles = {
            "database": "api",
            "identity": "api",
            "status": "status-publisher",
            "egress": "worker",
            "telemetry-client": "api",
            "telemetry-sender": "telemetry-sender",
        }
        protocol = self.members["consumer"]["environment"].get(
            "AELEV_ASC_KAFKA_SECURITY_PROTOCOL"
        )
        if protocol == "SSL":
            self.roles["kafka"] = "consumer"
        elif protocol != "PLAINTEXT":
            raise ValueError("ASC_INSTALL_MIGRATION_KAFKA_PROFILE_INVALID")

    def source_unchanged(self) -> None:
        if collect(self.docker, self.request) != self.inventory:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")

    def verified(self) -> bool:
        self.source_unchanged()
        if self.report.is_symlink():
            raise ValueError("ASC_INSTALL_MIGRATION_REPORT_CHANGED")
        if not self.report.exists():
            return False
        document = load(self.report)
        expected: list[dict[str, Any]] = []
        for role, member in sorted(self.roles.items()):
            raw = self.docker.read_material(
                self.members[member], image_id=self.image, role=role
            )
            volume = self.docker.resource_name(role)
            if self.docker.inspect("volume", volume) is None:
                return False
            answer = self.docker.task(
                image_id=self.image,
                module=HELPER,
                arguments=("verify", "--root", TARGET),
                payload=raw,
                volumes=((volume, role, TARGET, True),),
            )
            if json.loads(answer) != {
                "ready": True,
                "code": "ASC_INSTALL_MATERIAL_READY",
            }:
                return False
            expected.append(
                {
                    "code": "ASC_INSTALL_MIGRATION_MATERIAL_VERIFIED",
                    "role": role,
                    "volume": volume,
                    "files": len(json.loads(raw)["files"]),
                    "bundle_sha256": hashlib.sha256(raw).hexdigest(),
                    "source_changed": False,
                    "runtime_switched": False,
                }
            )
        self.source_unchanged()
        return document == self.result(expected)

    def result(self, materials: list[dict[str, Any]]) -> dict[str, Any]:
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": self.docker.installation_id,
            "inventory_sha256": hashlib.sha256(encode(self.inventory)).hexdigest(),
            "helper_image": self.image,
            "materials": materials,
            "runtime_switched": False,
            "installation_ready": False,
        }
        if self.tls_issuers:
            result["tls_issuers_sha256"] = hashlib.sha256(
                encode(self.tls_issuers)
            ).hexdigest()
        return result

    def apply(self, operation: str) -> None:
        del operation  # Journal owns the durable operation identity.
        self.source_unchanged()
        values = [
            transfer(
                self.docker,
                self.members[member],
                image_id=self.image,
                role=role,
                refresh_tls=self.refresh_tls,
                tls_issuers=self.tls_issuers.get(role),
            )
            for role, member in sorted(self.roles.items())
        ]
        self.source_unchanged()
        if self.report.exists() or self.report.is_symlink():
            raise ValueError("ASC_INSTALL_MIGRATION_REPORT_PRESERVED")
        atomic(self.report, encode(self.result(values)))

    def run(self) -> None:
        self.journal.perform(
            "migrate", apply=self.apply, verify=self.verified, repeat_safe=True
        )


def stage(
    document: dict[str, Any],
    daemon_id: str,
    root: Path,
    *,
    docker: Docker | None = None,
) -> dict[str, Any]:
    """Entry shared by the container CLI and bounded local integration checks."""
    if set(document) - {"tls_issuers"} != {"inventory", "helper_image"}:
        raise ValueError("ASC_INSTALL_MIGRATION_REQUEST_INVALID")
    tls_issuers = issuer_inputs(document.get("tls_issuers", {}))
    inventory = cast(dict[str, Any], document["inventory"])
    image = document["helper_image"]
    if (
        not isinstance(image, str)
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("ASC_INSTALL_MIGRATION_HELPER_INVALID")
    if docker is None:
        docker = Docker(
            inventory["source_project"], inventory["installation_id"], daemon_id
        )
    if (
        docker.installation_id != inventory["installation_id"]
        or docker.project != inventory["source_project"]
    ):
        raise ValueError("ASC_INSTALL_MIGRATION_SCOPE_INVALID")
    docker.require_owned("volume", docker.resource_name("operator"), "operator")
    description = docker.inspect("image", image)
    if (
        description is None
        or description.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.installation-helper")
        != "1"
        or description.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.egress-staging-refresh")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
    if (
        tls_issuers
        and description.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.tls-staging-issuers")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_TLS_STAGING_HELPER_REQUIRED")
    request = {
        "owner": "advance-screening",
        "schema_version": 1,
        "project": docker.project,
        "installation_id": docker.installation_id,
        "targets": [
            {key: member[key] for key in ("role", "container_id", "image_id")}
            for member in inventory["containers"]
        ],
    }
    if collect(docker, request) != inventory:
        raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
    with operation(docker, daemon_id, root) as root:
        return _revision(
            docker,
            inventory,
            image,
            daemon_id,
            root,
            refresh_tls=(
                description.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.tls-staging-refresh")
                == "1"
            ),
            tls_issuers=tls_issuers,
        )


def _revision(
    docker: Docker,
    inventory: dict[str, Any],
    image: str,
    daemon_id: str,
    root: Path,
    *,
    refresh_tls: bool = False,
    tls_issuers: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Caller holds the shared owner lease; the original journal owns mutation."""
    public_plan = {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory_sha256": hashlib.sha256(encode(inventory)).hexdigest(),
        "helper_image": image,
    }
    if tls_issuers:
        public_plan["tls_issuers_sha256"] = hashlib.sha256(
            encode(tls_issuers)
        ).hexdigest()
    revision = hashlib.sha256(encode(public_plan)).hexdigest()
    journal = Journal(
        root / "migration-material" / revision,
        installation_id=docker.installation_id,
        role="control",
        project=docker.project,
        daemon_id=daemon_id,
        public_plan=public_plan,
    )
    with journal.exclusive():
        migration = Migration(
            docker,
            journal,
            inventory,
            image,
            refresh_tls=refresh_tls,
            tls_issuers=tls_issuers,
        )
        migration.run()
        result = load(migration.report)
    return cast(dict[str, Any], result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if str(arguments.request) == "-":
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError("ASC_INSTALL_MIGRATION_REQUEST_TOO_LARGE")
            document = json.loads(raw)
        else:
            document = load(arguments.request, 65536)
        result = stage(
            document, arguments.daemon_id, Path("/var/lib/aelev-installation")
        )
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
