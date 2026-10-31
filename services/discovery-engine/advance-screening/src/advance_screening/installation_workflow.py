"""Resume the canonical preparation stages; this never hands over runtime writers."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from .installation_backup_operator import backup
from .installation_bindings import capture
from .installation_client import reserve_root
from .installation_docker import Docker, image_reference
from .installation_files import atomic
from .installation_journal import load, reason
from .installation_material import existing
from .installation_migration import stage
from .installation_operator import observe, operation
from .installation_plan import Plan
from .installation_prepare_cli import prepare
from .installation_restore_operator import restore
from .installation_selection import select
from .installation_tls_staging import issuer_inputs
from .json_codec import encode

LOGGER = logging.getLogger(__name__)


def digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def request(document: dict[str, Any]) -> tuple[Plan, dict[str, Any], str]:
    """Reject caller-defined commands, stage skipping and implicit sources."""
    if (
        set(document) - {"tls_issuers"}
        != {"owner", "schema_version", "plan", "inventory", "restore_image"}
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or not isinstance(document["inventory"], dict)
        or not isinstance(document["restore_image"], str)
    ):
        raise ValueError("ASC_INSTALL_WORKFLOW_REQUEST_INVALID")
    issuer_inputs(document.get("tls_issuers", {}))
    try:
        plan = Plan.model_validate(document["plan"])
    except ValidationError:
        raise ValueError("ASC_INSTALL_PLAN_INVALID") from None
    inventory = cast(dict[str, Any], document["inventory"])
    if (
        inventory.get("installation_id") != plan.installation_id
        or inventory.get("source_project") != plan.control.project
        or (plan.postgresql.database, plan.postgresql.role)
        != ("advance_screening", "advance_screening")
    ):
        raise ValueError("ASC_INSTALL_WORKFLOW_SCOPE_INVALID")
    return plan, inventory, image_reference(document["restore_image"])


def unchanged(path: Path, value: dict[str, Any], code: str) -> None:
    """Never overwrite the selected generation or a completed derived receipt."""
    if path.exists() or path.is_symlink():
        if existing(path, 0o600) != encode(value):
            raise ValueError(code)
    else:
        atomic(path, encode(value))


def execute_phase(
    phase: str,
    docker: Docker,
    plan: Plan,
    inventory: dict[str, Any],
    images: dict[str, str],
    restore_image: str,
    daemon_id: str,
    root: Path,
    tls_issuers: dict[str, dict[str, str]] | None = None,
    *,
    preparation_archives: bool = False,
    preparation_source: str | None = None,
) -> dict[str, Any]:
    """Each child remains the sole owner of its own intent and retry history."""
    if phase == "credentials":
        return stage(
            {
                "inventory": inventory,
                "helper_image": images["installer"],
                **({"tls_issuers": tls_issuers} if tls_issuers else {}),
            },
            daemon_id,
            root,
            docker=docker,
        )
    if phase == "backup":
        if preparation_archives:
            return backup(
                docker, plan, images["installer"], daemon_id, preparation=True
            )
        return backup(docker, plan, images["installer"], daemon_id)
    if phase == "restore":
        if preparation_archives:
            if preparation_source is None:
                raise ValueError("ASC_INSTALL_WORKFLOW_BACKUP_MISSING")
            return restore(
                docker, restore_image, daemon_id, preparation_source=preparation_source
            )
        return restore(docker, restore_image, daemon_id)
    if phase == "configuration":
        return prepare(
            plan.public(),
            daemon_id,
            root,
            inventory=inventory,
            docker=docker,
            selected_images=images,
        )
    raise ValueError("ASC_INSTALL_WORKFLOW_PHASE_INVALID")


def run(
    document: dict[str, Any],
    daemon_id: str,
    root: Path,
    *,
    docker: Docker | None = None,
) -> dict[str, Any]:
    """Reverify every canonical child before emitting a preparation-only receipt."""
    plan, inventory, restore_reference = request(document)
    tls_issuers = issuer_inputs(document.get("tls_issuers", {}))
    if docker is None:
        docker = Docker(plan.control.project, plan.installation_id, daemon_id)
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
        or docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id
    ):
        raise ValueError("ASC_INSTALL_WORKFLOW_SCOPE_INVALID")
    docker.require_owned("volume", docker.resource_name("operator"), "operator")
    docker.wait_idle()
    selected = select(docker, plan)
    restore_image = docker.image(
        restore_reference, production=plan.environment == "production"
    )
    preparation_archives = False
    for identifier, label in (
        (selected["installer"], "io.aelev.asc.installation-helper"),
        (restore_image, "io.aelev.asc.restore-helper"),
    ):
        image = docker.inspect("image", identifier)
        if (
            image is None
            or image.get("Id") != identifier
            or image.get("Config", {}).get("Labels", {}).get(label) != "1"
        ):
            raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
        capable = (
            image["Config"]["Labels"].get("io.aelev.asc.credential-archives") == "1"
        )
        if label == "io.aelev.asc.installation-helper":
            preparation_archives = capable
        elif preparation_archives and not capable:
            raise ValueError("ASC_INSTALL_DATABASE_CREDENTIAL_HELPER_REQUIRED")
    bindings = capture(docker, inventory)
    bindings.overrides(plan)
    public_request = {**document, "plan": plan.public()}
    request_digest = digest(public_request)
    selection = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "project": plan.control.project,
        "daemon_id": daemon_id,
        "request_digest": request_digest,
        "bindings_digest": hashlib.sha256(bindings.document).hexdigest(),
        "images": selected,
        "restore_image": restore_image,
    }
    with operation(docker, daemon_id, root) as root:
        parent = reserve_root(
            root / "existing-preparation", "installer-control", plan.installation_id
        )
        context = reserve_root(
            parent / request_digest, "installer-control", plan.installation_id
        )
        unchanged(
            context / "selection.json",
            selection,
            "ASC_INSTALL_WORKFLOW_SELECTION_CHANGED",
        )
        reports: dict[str, Any] = {}

        def confirm() -> None:
            if capture(docker, inventory) != bindings:
                raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")

        for phase in ("credentials", "backup", "restore", "configuration"):
            result = observe(
                docker,
                phase,
                lambda phase=phase: execute_phase(
                    phase,
                    docker,
                    plan,
                    inventory,
                    selected,
                    restore_image,
                    daemon_id,
                    root,
                    tls_issuers,
                    preparation_archives=preparation_archives,
                    preparation_source=(
                        reports["backup"]["source_sha256"]
                        if phase == "restore" and preparation_archives
                        else None
                    ),
                ),
                confirm,
            )
            if phase == "restore" and reports["backup"] != result.get("archive"):
                raise ValueError("ASC_INSTALL_WORKFLOW_BACKUP_MISMATCH")
            reports[phase] = result
        docker.require_idle()
        if capture(docker, inventory) != bindings:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        report = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "code": "ASC_INSTALL_EXISTING_PREPARATION_COMPLETE_NOT_DEPLOYED",
            "request_digest": request_digest,
            "selection_digest": digest(selection),
            "stages": {name: digest(value) for name, value in reports.items()},
            "configuration_path": reports["configuration"]["configuration_path"],
            "configuration_manifest_sha256": reports["configuration"][
                "configuration_manifest_sha256"
            ],
            "installation_ready": False,
            "runtime_started": False,
            "queue_resumed": False,
        }
        unchanged(
            context / "preparation-result.json",
            report,
            "ASC_INSTALL_WORKFLOW_RESULT_CHANGED",
        )
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if str(args.request) == "-":
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError("ASC_INSTALL_PLAN_TOO_LARGE")
            document = json.loads(raw)
        else:
            document = load(args.request, 65536)
        result = run(document, args.daemon_id, Path("/var/lib/aelev-installation"))
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        LOGGER.error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
