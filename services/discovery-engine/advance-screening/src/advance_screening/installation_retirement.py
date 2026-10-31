"""Journal removal of fully preserved, exact stopped predecessor shells."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import installation_activation as activation
from . import installation_recovery_handoff as recovery
from .events import object_value
from .installation_container_logs import MAX_BYTES, capture
from .installation_handover import preserve
from .installation_journal import Journal
from .installation_operator import operation
from .installation_scope import ROLES
from .installation_state import ROLES as STATE_ROLES
from .installation_state_archive import archive_proof

if TYPE_CHECKING:
    from .installation_docker import Docker
    from .installation_lifecycle import Lifecycle


def snapshot(actor: Lifecycle, role: str) -> dict[str, Any]:
    journal = actor.journal(role, "retirement", read_only=True)
    if activation.public(journal.root / "deployment-binding.json") != journal.binding:
        raise ValueError("ASC_INSTALL_RETIREMENT_PROOF_CHANGED")
    value = activation.public(journal.root / "preserved.json")
    selection = activation.public(actor.root / "retirement-selection.json")
    logs = object_value(value.get("logs"))
    if (
        set(value)
        != {
            "owner",
            "schema_version",
            "generation",
            "predecessor",
            "protection_sha256",
            "logs",
        }
        or value["owner"] != "advance-screening"
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["generation"] != actor.generation
        or value["predecessor"] != actor.stopped[role]
        or value["protection_sha256"] != activation.digest(selection)
        or set(selection)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "project",
            "daemon_id",
            "generation",
            "recipe_sha256",
            "archives_sha256",
            "activation_sha256",
            "rollback_images",
        }
        or selection.get("owner") != "advance-screening"
        or type(selection.get("schema_version")) is not int
        or selection["schema_version"] != 1
        or selection.get("activation_sha256") != actor.root.name
        or selection.get("rollback_images")
        != {key: row["image_id"] for key, row in actor.stopped.items()}
        or selection.get("installation_id") != actor.docker.installation_id
        or selection.get("daemon_id") != actor.daemon
        or selection.get("project") != actor.docker.project
        or selection.get("generation") != actor.generation
        or selection.get("recipe_sha256") != actor.sha256
        or set(logs) != {"container_id", "format", "file", "bytes", "sha256"}
        or logs["container_id"] != actor.stopped[role]["container_id"]
        or logs["format"] != "docker-logs-raw-stream"
        or logs["file"]
        not in {"docker-logs-1.bin", "docker-logs-2.bin", "docker-logs-3.bin"}
        or type(logs["bytes"]) is not int
        or not 0 <= logs["bytes"] <= MAX_BYTES
    ):
        raise ValueError("ASC_INSTALL_RETIREMENT_PROOF_CHANGED")
    proof = archive_proof(journal.root / logs["file"], time.monotonic() + 30)
    if proof != {key: logs[key] for key in ("file", "bytes", "sha256")}:
        raise ValueError("ASC_INSTALL_RETIREMENT_LOG_CHANGED")
    return value


def removed(actor: Lifecycle, role: str) -> None:
    """Absence alone never proves authorized retirement; require our old intent."""
    path = actor.root / role / "retirement"
    if not path.is_dir() or path.is_symlink():
        raise ValueError("ASC_INSTALL_ACTIVATION_PREDECESSOR_MISSING")
    journal = actor.journal(role, "retirement", read_only=True)
    snapshot(actor, role)
    records = journal.replay()
    image = actor.docker.inspect("image", actor.stopped[role]["image_id"])
    if image is None or image.get("Id") != actor.stopped[role]["image_id"]:
        raise ValueError("ASC_INSTALL_RETIREMENT_ROLLBACK_IMAGE_MISSING")
    configured = next(
        (r for r in reversed(records) if r["phase"] == "configuration"), None
    )
    runtime = next((r for r in reversed(records) if r["phase"] == "runtime"), None)
    if (
        configured is None
        or configured["result"] != "COMPLETE"
        or runtime is None
        or runtime["result"] == "DRIFT"
        or not any(r["phase"] == "runtime" and r["result"] == "INTENT" for r in records)
    ):
        raise ValueError("ASC_INSTALL_RETIREMENT_ABSENCE_NOT_OWNED")


def protection(
    actor: Lifecycle, document: dict[str, Any], root: Path, helper: str
) -> dict[str, Any]:
    old_request = document["snapshot"]["handover"]
    stopped = activation.public(
        root / "existing-handover" / activation.digest(old_request) / "result.json"
    )
    archives = object_value(stopped.get("state_archives"))
    generation: dict[str, Any] = {}
    for role, (source, _) in STATE_ROLES.items():
        previous = actor.stopped[source]
        generation[role] = {
            **actor.volumes[role],
            **{
                key: previous[key]
                for key in (
                    "image_id",
                    "started_at",
                    "finished_at",
                    "restart_count",
                    "restart_policy",
                )
            },
        }
    if (
        archives.get("owner") != "advance-screening"
        or type(archives.get("schema_version")) is not int
        or archives["schema_version"] != 1
        or archives.get("installation_id") != actor.docker.installation_id
        or archives.get("code") != "ASC_INSTALL_STATE_BACKUPS_VERIFIED_NOT_DEPLOYED"
        or archives.get("generation_sha256") != activation.digest(generation)
        or archives.get("runtime_switched") is not False
        or archives.get("queue_resumed") is not False
        or set(object_value(archives.get("volumes"))) != set(STATE_ROLES)
    ):
        raise ValueError("ASC_INSTALL_RETIREMENT_ARCHIVES_NOT_VERIFIED")
    for role in STATE_ROLES:
        actor.docker.verify_state_archive(
            image_id=helper,
            role=role,
            generation=activation.digest(generation[role]),
            proof=object_value(archives["volumes"][role]),
            daemon_id=actor.daemon,
        )
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": actor.docker.installation_id,
        "project": actor.docker.project,
        "daemon_id": actor.daemon,
        "generation": actor.generation,
        "recipe_sha256": actor.sha256,
        "archives_sha256": activation.digest(archives),
        "activation_sha256": activation.digest(document),
        "rollback_images": {
            role: row["image_id"] for role, row in actor.stopped.items()
        },
    }


def remove_one(actor: Lifecycle, role: str) -> None:
    """Execute the exact removal after the caller's complete joint preflight."""
    actor.check_recipe()
    journal = actor.journal(role, "retirement")

    def absent() -> bool:
        if (
            actor.docker.inspect("container", actor.stopped[role]["container_id"])
            is not None
        ):
            actor.predecessor(role)
            return False
        removed(actor, role)
        return True

    def remove(_: str) -> None:
        actor.check_recipe()
        snapshot(actor, role)
        actor.docker.remove_predecessor(actor.stopped[role], actor.generation)

    actor.phase(journal, "runtime", remove, absent)


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if (
        set(value)
        != {
            "owner",
            "schema_version",
            "action",
            "activation",
            "receipt",
            "allow_remove_stopped_predecessors",
        }
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("action") != "retire-predecessors"
        or value.get("allow_remove_stopped_predecessors") is not True
    ):
        raise ValueError("ASC_INSTALL_RETIREMENT_NOT_AUTHORIZED")
    document, receipt = object_value(value["activation"]), object_value(
        value["receipt"]
    )
    with operation(docker, daemon_id, root):
        checked = recovery.run(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "action": "confirm",
                "activation": document,
                "receipt": receipt,
            },
            docker,
            daemon_id,
            root,
        )
        if checked.get("recovery_transferred") is not True:
            raise ValueError("ASC_INSTALL_RETIREMENT_BUDGET_UNCONFIRMED")
        context = root / "runtime-activation" / activation.digest(document)
        report = activation.public(context / "result.json")
        source = document["snapshot"]["handover"]["recovery"]
        budgets = recovery.confirmed_budgets(receipt, source, report, context, docker)
        _, actor = activation.inspect_release(
            document, docker, daemon_id, root, budgets=budgets
        )
        helper = activation.prepared.completed(
            document["preparation"], docker, daemon_id, root
        )["images"]["installer"]
        guarded = protection(actor, document, root, helper)
        preserve(context / "retirement-selection.json", guarded)
        observations = context / "retirement-observations"
        observations.mkdir(mode=0o700, exist_ok=True)
        preserve(observations / (activation.digest(receipt) + ".json"), receipt)
        # Check every old image and the complete new set before even staging logs.
        for role in sorted(ROLES):
            image = docker.inspect("image", actor.stopped[role]["image_id"])
            if image is None or image.get("Id") != actor.stopped[role]["image_id"]:
                raise ValueError("ASC_INSTALL_RETIREMENT_ROLLBACK_IMAGE_MISSING")
        actor.verified(budgets)
        for role in sorted(ROLES):
            journal = actor.journal(role, "retirement")

            def saved(role: str = role, journal: Journal = journal) -> bool:
                if not (journal.root / "preserved.json").exists():
                    return False
                snapshot(actor, role)
                return True

            def save(_: str, role: str = role, journal: Journal = journal) -> None:
                actor.predecessor(role)
                attempt = sum(
                    r["phase"] == "configuration" and r["result"] == "INTENT"
                    for r in journal.records
                )
                logs = capture(
                    actor.stopped[role]["container_id"],
                    journal.root / f"docker-logs-{attempt}.bin",
                    deadline=time.monotonic() + 120,
                )
                actor.predecessor(role)
                preserve(
                    journal.root / "preserved.json",
                    {
                        "owner": "advance-screening",
                        "schema_version": 1,
                        "generation": actor.generation,
                        "predecessor": actor.stopped[role],
                        "protection_sha256": activation.digest(guarded),
                        "logs": logs,
                    },
                )

            actor.phase(journal, "configuration", save, saved)
        # A late defect in any role cannot delete the first predecessor.
        actor.verified(budgets)
        for role in sorted(ROLES):
            snapshot(actor, role)
        for role in sorted(ROLES):
            actor.verified(budgets)
            remove_one(actor, role)
        actor.verified(budgets)
        activation.inspect_release(document, docker, daemon_id, root, budgets=budgets)
        result = {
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
        preserve(context / "retirement-result.json", result)
        return result
