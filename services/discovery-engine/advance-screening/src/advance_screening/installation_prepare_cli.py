"""Operator entry for configuration preparation, not a complete installation."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .installation_bindings import ExistingBindings, capture
from .installation_docker import Docker
from .installation_journal import Journal, load, reason
from .installation_material import existing
from .installation_operator import operation
from .installation_plan import Plan
from .installation_preparation import Preparation, preparation_plan
from .installation_selection import references
from .json_codec import encode


def prepare(
    document: dict[str, Any],
    daemon_id: str,
    root: Path,
    *,
    inventory: dict[str, Any] | None = None,
    docker: Docker | None = None,
    selected_images: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate exact ownership before reading or changing the operator root."""
    try:
        plan = Plan.model_validate(document)
    except ValidationError:
        raise ValueError("ASC_INSTALL_PLAN_INVALID") from None
    if docker is None:
        docker = Docker(plan.control.project, plan.installation_id, daemon_id)
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
    ):
        raise ValueError("ASC_INSTALL_PREPARATION_SCOPE_INVALID")
    docker.require_owned("volume", docker.resource_name("operator"), "operator")
    if root.is_symlink() or any(parent.is_symlink() for parent in root.parents):
        raise ValueError("ASC_INSTALL_OPERATOR_ROOT_INVALID")
    if inventory is None and any(
        (root / name).exists() or (root / name).is_symlink()
        for name in (
            "migration-material",
            "material-migration.json",
            "existing-configuration",
            "existing-preparation",
            "existing-handover",
            "cutover-snapshots",
            "state-backups",
        )
    ):
        raise ValueError("ASC_INSTALL_EXISTING_INVENTORY_REQUIRED")
    image = docker.image(
        plan.images.installer, production=plan.environment == "production"
    )
    if selected_images is not None:
        references(plan, selected_images)
        if selected_images["installer"] != image:
            raise ValueError("ASC_INSTALL_IMAGE_SELECTION_CHANGED")
    description = docker.inspect("image", image)
    if (
        description is None
        or description.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.installation-helper")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
    selected = capture(docker, inventory) if inventory is not None else None
    if selected is not None:
        selected.overrides(plan)
    with operation(docker, daemon_id, root) as root:
        return _configuration(
            plan, docker, daemon_id, root, image, selected, inventory, selected_images
        )


def _configuration(
    plan: Plan,
    docker: Docker,
    daemon_id: str,
    root: Path,
    image: str,
    selected: ExistingBindings | None,
    inventory: dict[str, Any] | None,
    selected_images: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run the original per-configuration journal under the shared owner lease."""
    operator_root = root
    public = preparation_plan(plan, image, selected, selected_images)
    if selected is not None:
        from .installation_client import reserve_root

        parent = root / "existing-configuration"
        if parent.is_symlink():
            raise ValueError("ASC_INSTALL_OPERATOR_ROOT_INVALID")
        parent = reserve_root(parent, "installer-control", plan.installation_id)
        root = parent / hashlib.sha256(encode(public)).hexdigest()

    def source_check() -> bool:
        if selected is None or inventory is None:
            raise ValueError("ASC_INSTALL_PREPARATION_SOURCE_NOT_BOUND")
        try:
            return capture(docker, inventory) == selected
        except ValueError as error:
            if str(error).startswith(
                (
                    "ASC_INSTALL_MIGRATION_SOURCE_",
                    "ASC_INSTALL_INVENTORY_",
                    "ASC_INSTALL_EXISTING_",
                    "ASC_INSTALL_UI_SOURCE_",
                    "ASC_INSTALL_PUBLIC_",
                    "ASC_INSTALL_STATE_",
                )
            ):
                return False
            raise

    journal = Journal(
        root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id=daemon_id,
        public_plan=public,
    )
    with journal.exclusive():
        Preparation(
            plan,
            docker,
            journal,
            image,
            existing=selected,
            source_check=source_check if selected is not None else None,
            selected_images=selected_images,
        ).run()
    result: dict[str, Any] = {
        "owner": "advance-screening",
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_CONFIGURATION_PREPARED_NOT_DEPLOYED",
        "configuration": "COMPLETE",
        "installation_ready": False,
        "runtime_started": False,
        "queue_resumed": False,
    }
    if selected_images is not None:
        configuration = journal.root / "configuration"
        result["configuration_path"] = str(configuration.relative_to(operator_root))
        result["configuration_manifest_sha256"] = hashlib.sha256(
            existing(configuration / "configuration-manifest.json", 0o600)
        ).hexdigest()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--existing-inventory", type=Path)
    parser.add_argument(
        "--root", type=Path, default=Path("/var/lib/aelev-installation")
    )
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if arguments.root != Path("/var/lib/aelev-installation"):
            raise ValueError("ASC_INSTALL_OPERATOR_ROOT_INVALID")
        if str(arguments.plan) == "-":
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError("ASC_INSTALL_PLAN_TOO_LARGE")
            document = json.loads(raw)
        else:
            document = load(arguments.plan, 65536)
        inventory = (
            load(arguments.existing_inventory) if arguments.existing_inventory else None
        )
        result = prepare(
            document, arguments.daemon_id, arguments.root, inventory=inventory
        )
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
