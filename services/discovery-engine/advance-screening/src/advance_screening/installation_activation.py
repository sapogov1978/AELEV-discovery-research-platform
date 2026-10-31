"""Activate one frozen release, retaining predecessors until public budget handoff."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import installation_cutover_snapshot as snapshot
from . import installation_prepared as prepared
from . import installation_workflow as workflow
from .events import object_value
from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_handover import completed as completed_handover
from .installation_handover import preserve
from .installation_journal import Journal, load, reason
from .installation_lifecycle import Lifecycle
from .installation_material import existing
from .installation_operator import observe, operation
from .installation_scope import ROLES
from .json_codec import encode
from .repository import HEAD


def digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def public(path: Path) -> dict[str, Any]:
    return object_value(json.loads(existing(path, 0o600)))


def oneshot(
    lifecycle: Lifecycle, role: str, *, payload: dict[str, Any] | None = None
) -> bytes:
    """A bounded observer never kills or duplicates a still-running owned helper."""
    if role not in {"worker", "migrator"}:
        raise ValueError("ASC_INSTALL_ACTIVATION_ONESHOT_ROLE_INVALID")
    lifecycle.check_recipe()
    image = lifecycle.recipe["services"]["advance-screening-" + role]["image"]
    return lifecycle.docker.runtime_oneshot(
        lifecycle.path, role, image, encode(payload) if payload is not None else None
    )


def probe(
    lifecycle: Lifecycle, plan: dict[str, Any], database: dict[str, Any], stage: str
) -> dict[str, Any]:
    value = object_value(
        json.loads(
            oneshot(
                lifecycle,
                "worker",
                payload={
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "plan": plan,
                    "database": database,
                    "stage": stage,
                    "scope": "control",
                },
            )
        )
    )
    try:
        age = (
            datetime.now(UTC) - datetime.fromisoformat(value["observed_at"])
        ).total_seconds()
    except (KeyError, ValueError, TypeError):
        raise ValueError("ASC_INSTALL_ACTIVATION_PROBE_INVALID") from None
    if (
        value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("installation_id") != lifecycle.docker.installation_id
        or value.get("code") != "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED"
        or value.get("stage") != stage
        or value.get("database_sha256") != digest(database)
        or not -5 <= age <= 30
        or value.get("inference_requested") is not False
        or value.get("queue_resumed") is not False
        or value.get("model_connection_verified") is not False
    ):
        raise ValueError("ASC_INSTALL_ACTIVATION_PROBE_INVALID")
    return value


def inspect_release(
    document: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
    *,
    budgets: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Lifecycle]:
    """No full readiness claim, recovery reset, predecessor removal or queue resume."""
    if (
        set(document) != {"owner", "schema_version", "preparation", "snapshot"}
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
    ):
        raise ValueError("ASC_INSTALL_ACTIVATION_REQUEST_INVALID")
    preparation = object_value(document["preparation"])
    source = object_value(document["snapshot"])
    plan, inventory, _ = workflow.request(preparation)
    handover_request = object_value(source.get("handover"))
    if (
        source.get("preparation") != preparation
        or source.get("plan") != plan.public()
        or handover_request.get("inventory") != inventory
        or docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
    ):
        raise ValueError("ASC_INSTALL_ACTIVATION_SCOPE_INVALID")
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        configuration = prepared.completed(preparation, docker, daemon_id, root)
        runtime = docker.inspect("image", configuration["images"]["runtime"])
        if (
            runtime is None
            or runtime.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.activation-probe")
            != "1"
            or runtime.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.control-model-independent")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_RUNTIME_PROTOCOL_MISMATCH")
        context = reserve_root(
            root / "runtime-activation" / digest(document),
            "installer-control",
            plan.installation_id,
        )
        selection_path = context / "selection.json"
        if budgets is not None and not (context / "result.json").is_file():
            raise ValueError("ASC_INSTALL_ACTIVATION_NOT_COMPLETE")
        if selection_path.exists() or selection_path.is_symlink():
            selection = public(selection_path)
            cutover = public(
                root
                / "cutover-snapshots"
                / digest({**source, "plan": plan.public()})
                / "result.json"
            )
            stopped = public(
                root / "existing-handover" / digest(handover_request) / "result.json"
            )
        else:
            cutover = snapshot.run(source, docker, daemon_id, root)
            stopped = completed_handover(handover_request, docker, daemon_id, root)
            selection = {
                "owner": "advance-screening",
                "schema_version": 1,
                "request_sha256": digest(document),
                "configuration_sha256": digest(configuration),
                "cutover_sha256": digest(cutover),
                "handover_sha256": digest(stopped),
                "daemon_id": daemon_id,
                "installation_id": plan.installation_id,
                "project": plan.control.project,
            }
        if (
            type(selection.get("schema_version")) is not int
            or selection
            != {
                "owner": "advance-screening",
                "schema_version": 1,
                "request_sha256": digest(document),
                "configuration_sha256": digest(configuration),
                "cutover_sha256": digest(cutover),
                "handover_sha256": digest(stopped),
                "daemon_id": daemon_id,
                "installation_id": plan.installation_id,
                "project": plan.control.project,
            }
            or cutover.get("configuration_sha256") != digest(configuration)
            or cutover.get("owner") != "advance-screening"
            or type(cutover.get("schema_version")) is not int
            or cutover.get("schema_version") != 1
            or cutover.get("installation_id") != plan.installation_id
            or cutover.get("code")
            != "ASC_INSTALL_CUTOVER_SNAPSHOT_VERIFIED_NOT_DEPLOYED"
            or cutover.get("preparation_sha256") != configuration["preparation_sha256"]
            or cutover.get("runtime_switched") is not False
            or cutover.get("queue_resumed") is not False
            or cutover.get("handover_sha256") != digest(stopped)
            or stopped.get("owner") != "advance-screening"
            or type(stopped.get("schema_version")) is not int
            or stopped.get("schema_version") != 1
            or stopped.get("installation_id") != plan.installation_id
            or stopped.get("code") != "ASC_INSTALL_HANDOVER_QUIESCED_NOT_DEPLOYED"
            or set(object_value(stopped.get("stopped"))) != ROLES
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_SELECTION_CHANGED")
        generation = digest(selection)
        model = public(
            root / configuration["configuration_path"] / "control.compose.json"
        )
        for role in ROLES:
            model["services"]["advance-screening-" + role]["labels"][
                "io.aelev.deployment"
            ] = generation
        preserve(context / "runtime.compose.json", model)
        rows: dict[str, Any] = {}
        for role in ROLES:
            path = (
                root
                / "existing-handover"
                / digest(handover_request)
                / role
                / "stopped.json"
            )
            raw = existing(path, 0o600)
            if hashlib.sha256(raw).hexdigest() != stopped["stopped"][role]:
                raise ValueError("ASC_INSTALL_ACTIVATION_STOPPED_PROOF_CHANGED")
            rows[role] = object_value(json.loads(raw))
            name = rows[role]["name"].removeprefix("/")
            rows[role]["config_hash"] = handover_request["recovery"]["targets"][name][
                "expected"
            ]["config_hash"]
        bindings = public(
            root / configuration["configuration_path"] / "existing-bindings.json"
        )
        lifecycle = Lifecycle(
            docker,
            context,
            daemon_id,
            generation,
            model,
            rows,
            bindings["state_volumes"],
        )
        if not selection_path.exists():
            checked = observe(
                docker,
                "activation-preflight",
                lambda: probe(
                    lifecycle, plan.public(), cutover["database"], "quiesced"
                ),
                lifecycle.check_recipe,
            )
            initial = context / "initial-preflight.json"
            if initial.exists() or initial.is_symlink():
                original = public(initial)
                if {k: v for k, v in original.items() if k != "observed_at"} != {
                    k: v for k, v in checked.items() if k != "observed_at"
                }:
                    raise ValueError("ASC_INSTALL_ACTIVATION_PREFLIGHT_CHANGED")
            else:
                preserve(initial, checked)
            preserve(selection_path, selection)
        elif not (context / "initial-preflight.json").is_file():
            raise ValueError("ASC_INSTALL_ACTIVATION_PREFLIGHT_MISSING")
        journal = Journal(
            context / "migration",
            installation_id=plan.installation_id,
            role="control",
            project=plan.control.project,
            daemon_id=daemon_id,
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "operation": "runtime-migration",
                "selection_sha256": generation,
            },
        )
        receipt = {
            "owner": "advance-screening",
            "schema_version": 1,
            "generation_sha256": generation,
            "image": configuration["images"]["runtime"],
            "schema_head": HEAD,
        }

        def migrate(stage: str) -> None:
            def verify() -> bool:
                path = context / "migration.json"
                if not path.exists() and not path.is_symlink():
                    return False
                if public(path) != receipt:
                    raise ValueError("ASC_INSTALL_ACTIVATION_MIGRATION_CHANGED")
                return True

            def apply(_: str) -> None:
                if stage != "quiesced":
                    raise ValueError("ASC_INSTALL_ACTIVATION_MIGRATION_WRITERS_PRESENT")
                oneshot(lifecycle, "migrator")
                preserve(context / "migration.json", receipt)

            def execute() -> dict[str, Any]:
                lifecycle.phase(journal, "migrate", apply, verify)
                return receipt

            observe(docker, "activation-migration", execute, lifecycle.check_recipe)
            observe(
                docker,
                "activation-before-start",
                lambda: probe(lifecycle, plan.public(), cutover["database"], stage),
                lifecycle.check_recipe,
            )

        result = (
            lifecycle.run(migrate) if budgets is None else lifecycle.verified(budgets)
        )
        final_probe = observe(
            docker,
            "activation-running",
            lambda: probe(lifecycle, plan.public(), cutover["database"], "running"),
            lifecycle.check_recipe,
        )
        if prepared.completed(preparation, docker, daemon_id, root) != configuration:
            raise ValueError("ASC_INSTALL_ACTIVATION_CONFIGURATION_CHANGED")
        report = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "generation_sha256": generation,
            "code": "ASC_INSTALL_RUNTIME_STARTED_HANDOVER_PENDING",
            "roles": result,
            "migration": receipt,
            "model_bundle_at_activation": public(context / "initial-preflight.json")[
                "bundle_digest"
            ],
            "model_connection_verified": final_probe["model_connection_verified"],
            "runtime_started": True,
            "predecessors_retained": True,
            "recovery_transferred": False,
            "installation_ready": False,
            "queue_resumed": False,
        }
        preserve(context / "result.json", report)
        return report, lifecycle


def run(
    document: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
    *,
    budgets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep the public receipt while sharing the canonical checked lifecycle."""
    return inspect_release(document, docker, daemon_id, root, budgets=budgets)[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        document = object_value(load(args.request, 262144))
        plan, _, _ = workflow.request(object_value(document["preparation"]))
        value = run(
            document,
            Docker(plan.control.project, plan.installation_id, args.daemon_id),
            args.daemon_id,
            Path("/var/lib/aelev-installation"),
        )
        sys.stdout.buffer.write(encode(value) + b"\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
