"""Fixed initial SSO stage behind the existing own container operator entry."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

from .installation_docker import Docker
from .installation_files import atomic
from .installation_material import existing
from .installation_operator import observe, operation
from .installation_plan import Plan
from .json_codec import encode


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """No configurable commands, mounts, secrets, client definitions or grants."""
    if (
        set(value) != {"owner", "schema_version", "action", "plan"}
        or value["owner"] != "advance-screening"
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["action"] != "initial-sso-prepare"
    ):
        raise ValueError("ASC_INSTALL_SSO_REQUEST_INVALID")
    try:
        plan = Plan.model_validate(value["plan"])
    except ValueError:
        raise ValueError("ASC_INSTALL_PLAN_INVALID") from None
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
        or docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id
    ):
        raise ValueError("ASC_INSTALL_SSO_SCOPE_INVALID")
    image_id = docker.image(
        plan.images.installer, production=plan.environment == "production"
    )
    image = docker.inspect("image", image_id)
    if (
        image is None
        or image.get("Id") != image_id
        or image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.sso-initialization")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_SSO_HELPER_PROTOCOL_MISMATCH")
    with operation(docker, daemon_id, root):
        if any(
            (root / name).exists() or (root / name).is_symlink()
            for name in (
                "migration-material",
                "material-migration.json",
                "existing-preparation",
                "existing-configuration",
                "existing-handover",
                "runtime-activation",
            )
        ):
            raise ValueError("ASC_INSTALL_SSO_EXISTING_MIGRATION_PRESERVED")
        for role in ("identity", "identity-admin", "operator"):
            docker.require_owned("volume", docker.resource_name(role), role)
        receipt = root / "initial-sso-result.json"
        previous = (
            existing(receipt, 0o600)
            if receipt.exists() or receipt.is_symlink()
            else None
        )
        state = docker.resource_name("sso-state")
        if previous is not None:
            docker.require_owned("volume", state, "sso-state")
        else:
            docker.volume("sso-state")
        docker.task(
            image_id=image_id,
            module="advance_screening.installation_material",
            arguments=[
                "initialize",
                "--root",
                "/var/lib/aelev-sso-state",
                "--role",
                "sso-state",
            ],
            volumes=[(state, "sso-state", "/var/lib/aelev-sso-state", False)],
            initialize_root=True,
        )
        docker.network("access", internal=False, subnet=plan.networks.access)
        payload = encode(plan.public())

        def execute() -> dict[str, Any]:
            raw = docker.task(
                image_id=image_id,
                module="advance_screening.installation_sso",
                arguments=["--daemon-id", daemon_id]
                + (["--verify-only"] if previous is not None else []),
                volumes=[
                    (
                        state,
                        "sso-state",
                        "/var/lib/aelev-sso-state",
                        False,
                    ),
                    (
                        docker.resource_name("identity"),
                        "identity",
                        "/var/lib/aelev-sso-identity",
                        True,
                    ),
                    (
                        docker.resource_name("identity-admin"),
                        "identity-admin",
                        "/var/lib/aelev-sso-admin",
                        True,
                    ),
                ],
                payload=payload,
                network_role="access",
                routes={name: "host-gateway" for name in plan.host_gateway_aliases},
            )
            if len(raw) > 8192:
                raise ValueError("ASC_INSTALL_SSO_RECEIPT_INVALID")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("ASC_INSTALL_SSO_RECEIPT_INVALID")
            return cast(dict[str, Any], result)

        result = observe(docker, "initial-sso", execute, lambda: None)
        if (
            set(result)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "code",
                "sso_provisioned",
                "specification_sha256",
                "installation_ready",
                "queue_resumed",
            }
            or result["owner"] != "advance-screening"
            or type(result["schema_version"]) is not int
            or result["schema_version"] != 1
            or result["installation_id"] != plan.installation_id
            or result["code"] != "ASC_INSTALL_SSO_VERIFIED"
            or result["sso_provisioned"] is not True
            or result["installation_ready"] is not False
            or result["queue_resumed"] is not False
            or not isinstance(result["specification_sha256"], str)
            or len(result["specification_sha256"]) != hashlib.sha256().digest_size * 2
            or any(c not in "0123456789abcdef" for c in result["specification_sha256"])
        ):
            raise ValueError("ASC_INSTALL_SSO_RECEIPT_INVALID")
        if previous is not None and previous != encode(result):
            raise ValueError("ASC_INSTALL_SSO_RECEIPT_CHANGED")
        if previous is None:
            atomic(receipt, encode(result))
        return result
