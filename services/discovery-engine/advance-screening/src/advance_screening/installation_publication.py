"""Export only an activated, budget-confirmed release with retired predecessors."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any

from . import installation_activation as activation
from . import installation_recovery_handoff as recovery
from . import installation_retirement as retirement
from .events import object_value
from .installation_handover import preserve
from .installation_operator import operation
from .installation_scope import ROLES


def run(
    value: dict[str, Any], docker: activation.Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if (
        set(value) != {"owner", "schema_version", "action", "activation", "receipt"}
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("action") != "publication-prepare"
    ):
        raise ValueError("ASC_INSTALL_PUBLICATION_REQUEST_INVALID")
    document, receipt = object_value(value["activation"]), object_value(
        value["receipt"]
    )
    with operation(docker, daemon_id, root):
        context = root / "runtime-activation" / activation.digest(document)
        retired = activation.public(context / "retirement-result.json")
        checked = recovery.run({**value, "action": "confirm"}, docker, daemon_id, root)
        if (
            checked.get("recovery_transferred") is not True
            or checked.get("predecessors_retained") is not False
        ):
            raise ValueError("ASC_INSTALL_PUBLICATION_PREDECESSORS_PRESENT")
        report = activation.public(context / "result.json")
        source = document["snapshot"]["handover"]["recovery"]
        budgets = recovery.confirmed_budgets(receipt, source, report, context, docker)
        _, actor = activation.inspect_release(
            document, docker, daemon_id, root, budgets=budgets
        )
        helper = activation.prepared.completed(
            document["preparation"], docker, daemon_id, root
        )["images"]["installer"]
        guarded = retirement.protection(actor, document, root, helper)
        if (
            retired
            != {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "code": "ASC_INSTALL_PREDECESSORS_RETIRED_NOT_PUBLISHED",
                "generation": actor.generation,
                "protection_sha256": activation.digest(guarded),
                "removed": {
                    role: actor.stopped[role]["container_id"] for role in sorted(ROLES)
                },
                "predecessors_removed": True,
                "installation_ready": False,
                "queue_resumed": False,
            }
            or activation.public(context / "retirement-selection.json") != guarded
        ):
            raise ValueError("ASC_INSTALL_PUBLICATION_RETIREMENT_CHANGED")
        for role in sorted(ROLES):
            if (
                docker.inspect("container", actor.stopped[role]["container_id"])
                is not None
            ):
                raise ValueError("ASC_INSTALL_PUBLICATION_PREDECESSORS_PRESENT")
            retirement.removed(actor, role)
        actor.check_recipe()
        raw = actor.path.read_bytes()
        hashes = docker.recipe_hashes(actor.path)
        if set(hashes) != set(actor.recipe["services"]):
            raise ValueError("ASC_INSTALL_PUBLICATION_SERVICE_HASHES_INVALID")
        entry = (Path(__file__).resolve().parents[2] / "compose.yml").read_bytes()
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "project": docker.project,
            "daemon_id": daemon_id,
            "code": "ASC_INSTALL_COMPOSE_PUBLICATION_PREPARED",
            "generation": actor.generation,
            "activation_sha256": activation.digest(document),
            "recipe_sha256": hashlib.sha256(raw).hexdigest(),
            "recipe_base64": base64.b64encode(raw).decode(),
            "entry_sha256": hashlib.sha256(entry).hexdigest(),
            "service_hashes": hashes,
            "predecessors_removed": True,
            "recovery_transferred": True,
            "installation_ready": False,
            "queue_resumed": False,
        }
        actor.verified(budgets)
        actor.check_recipe()
        preserve(context / "compose-publication.json", result)
        return result
