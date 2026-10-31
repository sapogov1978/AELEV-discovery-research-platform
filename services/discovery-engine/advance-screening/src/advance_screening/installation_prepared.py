"""Verify a completed frozen configuration without needing old runtime writers."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from .events import object_value
from .installation_bindings import ExistingBindings, derive
from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_journal import Journal, load, reason
from .installation_material import existing
from .installation_preparation import Preparation, Resolver, preparation_plan, resolve
from .installation_selection import references
from .installation_workflow import digest, request


def document(path: Path) -> dict[str, Any]:
    """Require private owned regular bytes, not an arbitrary caller's receipt."""
    return object_value(json.loads(existing(path, 0o600)))


def completed(
    value: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
    *,
    resolver: Resolver = resolve,
) -> dict[str, Any]:
    """Use original journals plus current artifacts; never adopt live old roles.

    This proves only configuration. Handover, fresh database preservation,
    model connectivity and runtime exclusivity remain separate mandatory gates.
    """
    plan, inventory, _ = request(value)
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
        or docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id
    ):
        raise ValueError("ASC_INSTALL_PREPARED_SCOPE_INVALID")
    docker.require_owned("volume", docker.resource_name("operator"), "operator")
    root = reserve_root(root, "installer-control", plan.installation_id, read_only=True)
    identity = digest({**value, "plan": plan.public()})
    context = reserve_root(
        root / "existing-preparation" / identity,
        "installer-control",
        plan.installation_id,
        read_only=True,
    )
    selected = document(context / "selection.json")
    if (
        set(selected)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "project",
            "daemon_id",
            "request_digest",
            "bindings_digest",
            "images",
            "restore_image",
        }
        or selected["owner"] != "advance-screening"
        or type(selected["schema_version"]) is not int
        or selected["schema_version"] != 1
        or selected["installation_id"] != plan.installation_id
        or selected["project"] != plan.control.project
        or selected["daemon_id"] != daemon_id
        or selected["request_digest"] != identity
    ):
        raise ValueError("ASC_INSTALL_PREPARED_SELECTION_CHANGED")
    images = object_value(selected["images"])
    if any(not isinstance(v, str) for v in images.values()):
        raise ValueError("ASC_INSTALL_PREPARED_SELECTION_CHANGED")
    references(plan, images)
    for identifier in [*images.values(), selected["restore_image"]]:
        if (
            not isinstance(identifier, str)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None
        ):
            raise ValueError("ASC_INSTALL_PREPARED_SELECTION_CHANGED")
        current = docker.inspect("image", identifier)
        if current is None or current.get("Id") != identifier:
            raise ValueError("ASC_INSTALL_PREPARED_IMAGE_UNAVAILABLE")
        if (
            identifier == images["installer"]
            and current.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.configuration-snapshot")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_PREPARED_HELPER_PROTOCOL_MISMATCH")
    receipt = document(context / "preparation-result.json")
    if (
        set(receipt)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "request_digest",
            "selection_digest",
            "stages",
            "configuration_path",
            "configuration_manifest_sha256",
            "installation_ready",
            "runtime_started",
            "queue_resumed",
        }
        or receipt["owner"] != "advance-screening"
        or type(receipt["schema_version"]) is not int
        or receipt["schema_version"] != 1
        or receipt["installation_id"] != plan.installation_id
        or receipt["code"] != "ASC_INSTALL_EXISTING_PREPARATION_COMPLETE_NOT_DEPLOYED"
        or receipt["request_digest"] != identity
        or receipt["selection_digest"] != digest(selected)
        or any(
            receipt[k] is not False
            for k in ("installation_ready", "runtime_started", "queue_resumed")
        )
    ):
        raise ValueError("ASC_INSTALL_PREPARED_RECEIPT_CHANGED")
    stages = object_value(receipt["stages"])
    if set(stages) != {"credentials", "backup", "restore", "configuration"} or any(
        not isinstance(v, str) or re.fullmatch(r"[a-f0-9]{64}", v) is None
        for v in stages.values()
    ):
        raise ValueError("ASC_INSTALL_PREPARED_RECEIPT_CHANGED")
    # The receipt may not choose a path. Find the exact original configuration
    # by its source binding and original plan, then verify the claimed path.
    binding_digest = selected["bindings_digest"]
    if (
        not isinstance(binding_digest, str)
        or re.fullmatch(r"[a-f0-9]{64}", binding_digest) is None
    ):
        raise ValueError("ASC_INSTALL_PREPARED_SELECTION_CHANGED")
    public = {
        **plan.public(),
        "helper_image_digest": images["installer"],
        "existing_bindings_digest": binding_digest,
        "selected_images": images,
    }
    configuration_root = root / "existing-configuration" / digest(public)
    journal = Journal(
        configuration_root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id=daemon_id,
        public_plan=public,
        read_only=True,
    )
    if document(journal.root / "deployment-binding.json") != journal.binding:
        raise ValueError("ASC_INSTALL_PREPARED_JOURNAL_CHANGED")
    records = journal.replay()
    if (
        not records
        or any(row["phase"] != "configuration" for row in records)
        or records[-1]["result"] != "COMPLETE"
    ):
        raise ValueError("ASC_INSTALL_PREPARED_NOT_COMPLETE")
    destination = journal.root / "configuration"
    bindings = ExistingBindings(
        existing(destination / "existing-bindings.json", 0o600),
        existing(destination / "model-release.json", 0o600),
    )
    projection = bindings.public()
    if (
        hashlib.sha256(bindings.document).hexdigest() != binding_digest
        or bindings
        != derive(
            inventory,
            projection["ui"],
            bindings.release,
            projection["source_artifacts"],
            projection["state_volumes"],
            projection.get("source_networks"),
        )
        or preparation_plan(plan, images["installer"], bindings, images) != public
    ):
        raise ValueError("ASC_INSTALL_PREPARED_BINDINGS_CHANGED")
    bindings.overrides(plan)
    manifest = hashlib.sha256(
        existing(destination / "configuration-manifest.json", 0o600)
    ).hexdigest()
    relative = str(destination.relative_to(root))
    original_result = {
        "owner": "advance-screening",
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_CONFIGURATION_PREPARED_NOT_DEPLOYED",
        "configuration": "COMPLETE",
        "installation_ready": False,
        "runtime_started": False,
        "queue_resumed": False,
        "configuration_path": relative,
        "configuration_manifest_sha256": manifest,
    }
    if (
        receipt["configuration_path"] != relative
        or receipt["configuration_manifest_sha256"] != manifest
        or stages["configuration"] != digest(original_result)
    ):
        raise ValueError("ASC_INSTALL_PREPARED_RECEIPT_CHANGED")

    def frozen_sources() -> bool:
        # The original source proof remains in its completed journal. Recheck
        # those exact anchors around helper reads, not vanished live containers.
        return (
            document(journal.root / "deployment-binding.json") == journal.binding
            and journal.replay() == records
            and document(context / "selection.json") == selected
            and document(context / "preparation-result.json") == receipt
            and existing(destination / "existing-bindings.json", 0o600)
            == bindings.document
            and existing(destination / "model-release.json", 0o600) == bindings.release
        )

    prepared = Preparation(
        plan,
        docker,
        journal,
        images["installer"],
        existing=bindings,
        source_check=frozen_sources,
        selected_images=images,
        resolver=resolver,
    )
    if not prepared.verified():
        raise ValueError("ASC_INSTALL_PREPARED_CONFIGURATION_CHANGED")
    if (
        document(context / "selection.json") != selected
        or document(context / "preparation-result.json") != receipt
    ):
        raise ValueError("ASC_INSTALL_PREPARED_RECEIPT_CHANGED")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_PREPARED_CONFIGURATION_VERIFIED_NOT_DEPLOYED",
        "preparation_sha256": digest(receipt),
        "selection_sha256": digest(selected),
        "configuration_path": relative,
        "configuration_manifest_sha256": manifest,
        "images": images,
        "restore_image": selected["restore_image"],
        "bindings_sha256": binding_digest,
        "installation_ready": False,
        "runtime_started": False,
        "queue_resumed": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        value = object_value(load(args.request, 65536))
        plan, _, _ = request(value)
        result = completed(
            value,
            Docker(plan.control.project, plan.installation_id, args.daemon_id),
            args.daemon_id,
            Path("/var/lib/aelev-installation"),
        )
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
