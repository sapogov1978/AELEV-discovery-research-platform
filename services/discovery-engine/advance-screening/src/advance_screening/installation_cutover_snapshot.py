"""Bind a fresh source/restore proof to an already quiesced handover generation."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import installation_handover as handover
from . import installation_prepared as prepared
from . import installation_workflow as workflow
from .events import object_value
from .installation_backup_operator import backup
from .installation_client import reserve_root
from .installation_docker import Docker, image_reference
from .installation_journal import load, reason
from .installation_operator import observe, operation
from .installation_plan import Plan
from .installation_restore_operator import restore
from .json_codec import encode


def digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def run(
    document: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Never stop/start roles or replace existing backup generations."""
    if (
        set(document)
        not in (
            {"owner", "schema_version", "plan", "handover", "restore_image"},
            {
                "owner",
                "schema_version",
                "plan",
                "handover",
                "restore_image",
                "preparation",
            },
        )
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
    ):
        raise ValueError("ASC_INSTALL_CUTOVER_REQUEST_INVALID")
    try:
        plan = Plan.model_validate(document["plan"])
    except ValidationError:
        raise ValueError("ASC_INSTALL_PLAN_INVALID") from None
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
        or (plan.postgresql.database, plan.postgresql.role)
        != ("advance_screening", "advance_screening")
    ):
        raise ValueError("ASC_INSTALL_CUTOVER_SCOPE_INVALID")
    previous = object_value(document["handover"])
    preparation = None
    if "preparation" in document:
        preparation = object_value(document["preparation"])
        original_plan, original_inventory, original_restore = workflow.request(
            preparation
        )
        if (
            original_plan.public() != plan.public()
            or original_inventory != previous.get("inventory")
            or original_restore != image_reference(document["restore_image"])
        ):
            raise ValueError("ASC_INSTALL_CUTOVER_PREPARATION_SCOPE_INVALID")
    with operation(docker, daemon_id, root):
        configuration = (
            prepared.completed(preparation, docker, daemon_id, root)
            if preparation is not None
            else None
        )
        stopped = handover.completed(previous, docker, daemon_id, root)
        generation = digest(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "project": docker.project,
                "daemon_id": daemon_id,
                "handover_request_sha256": stopped["request_sha256"],
                "stopped": stopped["stopped"],
            }
        )
        images: dict[str, str] = {}
        for role, reference, label in (
            ("backup", plan.images.installer, "io.aelev.asc.installation-helper"),
            ("restore", document["restore_image"], "io.aelev.asc.restore-helper"),
        ):
            identifier = docker.image(
                reference, production=plan.environment == "production"
            )
            image = docker.inspect("image", identifier)
            if (
                image is None
                or image.get("Config", {}).get("Labels", {}).get(label) != "1"
                or image["Config"]["Labels"].get("io.aelev.asc.database-generation")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_DATABASE_GENERATION_HELPER_REQUIRED")
            images[role] = identifier
        if configuration is not None and (
            images["backup"] != configuration["images"]["installer"]
            or images["restore"] != configuration["restore_image"]
        ):
            raise ValueError("ASC_INSTALL_CUTOVER_PREPARATION_IMAGES_CHANGED")
        docker.require_owned("volume", docker.resource_name("database"), "database")
        context = (
            root / "cutover-snapshots" / digest({**document, "plan": plan.public()})
        )
        context = reserve_root(context, "installer-control", docker.installation_id)
        selection = {
            "owner": "advance-screening",
            "schema_version": 1,
            "generation_sha256": generation,
            "images": images,
            "handover_sha256": digest(stopped),
        }
        if configuration is not None:
            selection["configuration_sha256"] = digest(configuration)
        handover.preserve(context / "selection.json", selection)

        def confirm() -> None:
            if handover.completed(previous, docker, daemon_id, root) != stopped:
                raise ValueError("ASC_INSTALL_CUTOVER_HANDOVER_CHANGED")

        verified = observe(
            docker,
            "quiesced-journals",
            lambda: handover.run(previous, docker, daemon_id, root),
            confirm,
        )
        if verified != stopped:
            raise ValueError("ASC_INSTALL_CUTOVER_HANDOVER_CHANGED")
        archived = observe(
            docker,
            "quiesced-database-backup",
            lambda: backup(
                docker,
                plan,
                images["backup"],
                daemon_id,
                generation=generation,
            ),
            confirm,
        )
        handover.preserve(context / "backup.json", archived)
        restored = observe(
            docker,
            "quiesced-database-restore",
            lambda: restore(
                docker,
                images["restore"],
                daemon_id,
                generation=generation,
            ),
            confirm,
        )
        if (
            archived.get("generation_sha256") != generation
            or restored.get("archive") != archived
            or restored.get("database") != archived.get("source_database")
        ):
            raise ValueError("ASC_INSTALL_CUTOVER_DATABASE_MISMATCH")
        workers = [
            row
            for row in restored["database"]["process_control"]
            if row["role"] == "worker"
        ]
        if len(workers) != 1 or workers[0]["desired_state"] != "PAUSED":
            raise ValueError("ASC_INSTALL_DATABASE_QUEUE_NOT_PAUSED")
        handover.preserve(context / "restore.json", restored)
        confirm()
        if (
            preparation is not None
            and prepared.completed(preparation, docker, daemon_id, root)
            != configuration
        ):
            raise ValueError("ASC_INSTALL_CUTOVER_PREPARATION_CHANGED")
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_CUTOVER_SNAPSHOT_VERIFIED_NOT_DEPLOYED",
            "generation_sha256": generation,
            "handover_sha256": digest(stopped),
            "backup_sha256": archived["sha256"],
            "restore_proof_sha256": digest(restored),
            "database": restored["database"],
            "runtime_switched": False,
            "queue_resumed": False,
        }
        if configuration is not None:
            result["configuration_sha256"] = digest(configuration)
            result["preparation_sha256"] = configuration["preparation_sha256"]
        handover.preserve(context / "result.json", result)
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        document = load(args.request, 131072)
        plan = document["plan"]
        docker = Docker(
            plan["control"]["project"], plan["installation_id"], args.daemon_id
        )
        result = run(
            document, docker, args.daemon_id, Path("/var/lib/aelev-installation")
        )
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
