"""Drive the existing preparation and quiescence gates without manual receipts."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import installation_cutover_snapshot as snapshot
from . import installation_handover as handover
from . import installation_model_bootstrap as model_bootstrap
from . import installation_prepared as prepared
from . import installation_recovery as recovery
from . import installation_workflow as workflow
from .events import object_value
from .installation_activation import digest, public
from .installation_client import reserve_root
from .installation_docker import Docker, image_reference
from .installation_inventory import discover
from .installation_operator import observe, operation
from .installation_plan import Plan
from .installation_spire import control_descriptor, parameters
from .installation_tls_staging import issuer_inputs
from .installation_training_guard import training_guard
from .json_codec import encode


def request(value: dict[str, Any]) -> tuple[str, dict[str, Any], Plan]:
    action = value.get("action")
    fields = {"owner", "schema_version", "action", "deployment"}
    if action in {"deployment-quiesce", "deployment-bootstrap-writers"}:
        fields.add("receipt")
    if action in {"deployment-bootstrap-prepare", "deployment-bootstrap-writers"}:
        fields.add("bootstrap")
    if (
        set(value) != fields
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or action
        not in {
            "deployment-prepare",
            "deployment-quiesce",
            "deployment-bootstrap-configuration",
            "deployment-bootstrap-prepare",
            "deployment-bootstrap-writers",
        }
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_REQUEST_INVALID")
    deployment = object_value(value["deployment"])
    if (
        set(deployment) - {"tls_issuers"}
        != {"owner", "schema_version", "plan", "restore_image"}
        or deployment.get("owner") != "advance-screening"
        or type(deployment.get("schema_version")) is not int
        or deployment["schema_version"] != 1
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_REQUEST_INVALID")
    issuer_inputs(deployment.get("tls_issuers", {}))
    plan = Plan.model_validate(deployment["plan"])
    if not isinstance(deployment["restore_image"], str):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_REQUEST_INVALID")
    image_reference(deployment["restore_image"])
    normalized = {**deployment, "plan": plan.public()}
    return action, normalized, plan


def initial_probe(
    docker: Docker,
    context: Path,
    configuration: dict[str, Any],
    plan: Plan,
    root: Path,
    *,
    bootstrap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify control state without making model availability a startup gate."""
    model = public(root / configuration["configuration_path"] / "control.compose.json")
    role = object_value(model["services"]["advance-screening-worker"])
    image = docker.inspect("image", role["image"])
    if (
        image is None
        or image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.deployment-workflow")
        != "1"
        or image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.control-model-independent")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_RUNTIME_PROTOCOL_MISMATCH")
    path = context / "runtime.compose.json"
    handover.preserve(path, model)
    payload = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": plan.public(),
        "stage": "initial",
        "scope": "control",
    }
    if bootstrap is not None:
        if image["Config"].get("Labels", {}).get("io.aelev.asc.model-bootstrap") != "1":
            raise ValueError("ASC_INSTALL_DEPLOYMENT_RUNTIME_PROTOCOL_MISMATCH")
        payload.pop("scope")
        payload.update(stage="bootstrap", source=model_bootstrap.source(bootstrap))
    result = object_value(
        json.loads(
            docker.runtime_oneshot(path, "worker", role["image"], encode(payload))
        )
    )
    try:
        age = (
            datetime.now(UTC) - datetime.fromisoformat(result["observed_at"])
        ).total_seconds()
    except (ValueError, TypeError, KeyError):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_PREFLIGHT_INVALID") from None
    if bootstrap is not None:
        if (
            set(result)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "code",
                "source",
                "target",
                "bundle_digest",
                "observed_at",
                "runtime_ready",
                "inference_requested",
                "queue_resumed",
            }
            or result.get("owner") != "advance-screening"
            or type(result.get("schema_version")) is not int
            or result["schema_version"] != 1
            or result.get("installation_id") != docker.installation_id
            or result.get("code") != "ASC_INSTALL_MODEL_BOOTSTRAP_TRANSPORT_VERIFIED"
            or result.get("runtime_ready") is not False
            or result.get("inference_requested") is not False
            or result.get("queue_resumed") is not False
            or not -5 <= age <= 30
            or model_bootstrap.scope(result["source"])
            != model_bootstrap.scope(bootstrap)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", str(result.get("bundle_digest")))
            is None
        ):
            raise ValueError("ASC_INSTALL_DEPLOYMENT_PREFLIGHT_INVALID")
        model_bootstrap.source(result["source"])
        model_bootstrap.fresh(object_value(result["target"]).get("observed_at"))
        return result
    if (
        result.get("owner") != "advance-screening"
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result.get("installation_id") != docker.installation_id
        or result.get("code") != "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED"
        or result.get("stage") != "running"
        or not -5 <= age <= 30
        or result.get("inference_requested") is not False
        or result.get("queue_resumed") is not False
        or result.get("model_connection_verified") is not False
        or not isinstance(result.get("bundle_digest"), str)
        or re.fullmatch(r"sha256:[a-f0-9]{64}", result["bundle_digest"]) is None
        or result.get("model_sha256")
        != control_descriptor(parameters(plan))["model_digest"]
        or not isinstance(result.get("engine_sha256"), str)
        or not 1 <= len(result["engine_sha256"]) <= 256
        or result.get("adapter_sha256") is not None
        and (
            not isinstance(result["adapter_sha256"], str)
            or not 1 <= len(result["adapter_sha256"]) <= 256
        )
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_PREFLIGHT_INVALID")
    return result


def frozen(
    path: Path,
    deployment: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    selected = public(path)
    if (
        set(selected)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "daemon_id",
            "deployment_sha256",
            "preparation",
            "configuration_sha256",
            "recovery_request",
        }
        or selected["owner"] != "advance-screening"
        or type(selected["schema_version"]) is not int
        or selected["schema_version"] != 1
        or selected["installation_id"] != docker.installation_id
        or selected["daemon_id"] != daemon_id
        or selected["deployment_sha256"] != digest(deployment)
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_SELECTION_CHANGED")
    preparation = object_value(selected["preparation"])
    plan, inventory, restore = workflow.request(preparation)
    if plan.public() != deployment["plan"] or restore != deployment["restore_image"]:
        raise ValueError("ASC_INSTALL_DEPLOYMENT_SELECTION_CHANGED")
    captured = object_value(selected["recovery_request"])
    targets = object_value(
        {row["name"]: row["expected"] for row in captured["targets"]}
    )
    if (
        set(captured) != {"schema_version", "daemon_id", "action", "targets"}
        or type(captured["schema_version"]) is not int
        or captured["schema_version"] != 1
        or captured["daemon_id"] != daemon_id
        or captured["action"] != "status"
        or len(captured["targets"]) != 9
        or len(targets) != 9
        or any(
            targets.get(row["name"].removeprefix("/"), {}).get("id")
            != row["container_id"]
            for row in inventory["containers"]
        )
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_RECOVERY_SCOPE_CHANGED")
    configuration = prepared.completed(preparation, docker, daemon_id, root)
    if digest(configuration) != selected["configuration_sha256"]:
        raise ValueError("ASC_INSTALL_DEPLOYMENT_CONFIGURATION_CHANGED")
    return selected, configuration


def activation_request(
    selected: dict[str, Any], configuration: dict[str, Any], receipt: dict[str, Any]
) -> dict[str, Any]:
    preparation = selected["preparation"]
    stopped = {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory": preparation["inventory"],
        "recovery": receipt,
        "image_id": configuration["images"]["installer"],
    }
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "preparation": preparation,
        "snapshot": {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": preparation["plan"],
            "handover": stopped,
            "restore_image": preparation["restore_image"],
            "preparation": preparation,
        },
    }


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    action, deployment, plan = request(value)
    if (
        plan.installation_id != docker.installation_id
        or plan.control.project != docker.project
    ):
        raise ValueError("ASC_INSTALL_DEPLOYMENT_SCOPE_INVALID")
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        context = reserve_root(
            root / "control-deployments" / digest(deployment),
            "installer-control",
            docker.installation_id,
        )
        path = context / "selection.json"
        if not path.exists() and not path.is_symlink():
            if action not in {
                "deployment-prepare",
                "deployment-bootstrap-configuration",
                "deployment-bootstrap-prepare",
            }:
                raise ValueError("ASC_INSTALL_DEPLOYMENT_NOT_PREPARED")
            if (
                action == "deployment-bootstrap-configuration"
                and plan.compute.backend != "metal"
            ):
                raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID")
            inventory = discover(docker)
            preparation = {**deployment, "inventory": inventory}
            workflow.run(preparation, daemon_id, root, docker=docker)
            configuration = prepared.completed(preparation, docker, daemon_id, root)
            if action != "deployment-bootstrap-configuration":
                observe(
                    docker,
                    "deployment-model-before-suspend",
                    lambda: initial_probe(
                        docker,
                        context,
                        configuration,
                        plan,
                        root,
                        bootstrap=(
                            object_value(value["bootstrap"])
                            if action == "deployment-bootstrap-prepare"
                            else None
                        ),
                    ),
                    lambda: docker.require_idle(),
                )
            captured = recovery.capture(docker, inventory)
            selected = {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "daemon_id": daemon_id,
                "deployment_sha256": digest(deployment),
                "preparation": preparation,
                "configuration_sha256": digest(configuration),
                "recovery_request": captured,
            }
            handover.preserve(path, selected)
        selected, configuration = frozen(path, deployment, docker, daemon_id, root)
        if action == "deployment-bootstrap-configuration":
            if plan.compute.backend != "metal":
                raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID")
            # Preparation may hash/restore a large archive. It grants no stop
            # authority; the host must observe the source afresh afterwards.
            return {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "code": "ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_CONFIGURATION_PREPARED",
                "installation_ready": False,
                "queue_resumed": False,
            }
        bootstrap_file = context / "bootstrap-source.json"
        writers_file = context / "bootstrap-writers.json"
        if action in {"deployment-bootstrap-prepare", "deployment-bootstrap-writers"}:
            evidence = model_bootstrap.source(
                value["bootstrap"], current=not writers_file.exists()
            )
            if plan.compute.backend != "metal":
                raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID")
            if bootstrap_file.exists() or bootstrap_file.is_symlink():
                if model_bootstrap.scope(
                    public(bootstrap_file)
                ) != model_bootstrap.scope(evidence):
                    raise ValueError("ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_SOURCE_CHANGED")
            else:
                if action != "deployment-bootstrap-prepare":
                    raise ValueError("ASC_INSTALL_DEPLOYMENT_NOT_PREPARED")
                handover.preserve(bootstrap_file, evidence)
        completed = context / "quiesced.json"
        if completed.exists() or completed.is_symlink():
            activation = public(completed)
            if activation != activation_request(
                selected, configuration, public(context / "suspended.json")
            ):
                raise ValueError("ASC_INSTALL_DEPLOYMENT_ACTIVATION_CHANGED")
            if action == "deployment-quiesce" and value["receipt"] != public(
                context / "suspended.json"
            ):
                raise ValueError("ASC_INSTALL_DEPLOYMENT_SUSPEND_RECEIPT_CHANGED")
            return {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "code": "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
                "activation": activation,
                "installation_ready": False,
                "queue_resumed": False,
            }
        if writers_file.exists() or writers_file.is_symlink():
            receipt = public(context / "bootstrap-suspended.json")
            stopped = activation_request(selected, configuration, receipt)["snapshot"][
                "handover"
            ]
            proof = handover.training_writers_completed(
                stopped, docker, daemon_id, root
            )
            if proof != public(writers_file):
                raise ValueError("ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_WRITERS_CHANGED")
            if action in {
                "deployment-bootstrap-prepare",
                "deployment-bootstrap-writers",
            }:
                if (
                    action == "deployment-bootstrap-writers"
                    and value["receipt"] != receipt
                ):
                    raise ValueError("ASC_INSTALL_DEPLOYMENT_SUSPEND_RECEIPT_CHANGED")
                return {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "installation_id": docker.installation_id,
                    "code": "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED",
                    "writers": proof,
                    "installation_ready": False,
                    "queue_resumed": False,
                }
            if action == "deployment-prepare":
                observe(
                    docker,
                    "deployment-model-after-bootstrap",
                    lambda: initial_probe(docker, context, configuration, plan, root),
                    lambda: docker.require_idle(),
                )
                return {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "installation_id": docker.installation_id,
                    "code": "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED",
                    "receipt": receipt,
                    "installation_ready": False,
                    "queue_resumed": False,
                }
            if value["receipt"] != receipt:
                raise ValueError("ASC_INSTALL_DEPLOYMENT_SUSPEND_RECEIPT_CHANGED")
        if action in {"deployment-prepare", "deployment-bootstrap-prepare"}:
            observe(
                docker,
                "deployment-model-before-suspend",
                lambda: initial_probe(
                    docker,
                    context,
                    configuration,
                    plan,
                    root,
                    bootstrap=(
                        object_value(value["bootstrap"])
                        if action == "deployment-bootstrap-prepare"
                        else None
                    ),
                ),
                lambda: docker.require_idle(),
            )
            return {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "code": "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED",
                "request": recovery.command(selected["recovery_request"], "suspend"),
                "installation_ready": False,
                "queue_resumed": False,
            }
        receipt = object_value(value["receipt"])
        expected_targets = {
            row["name"]: row["expected"]
            for row in selected["recovery_request"]["targets"]
        }
        if {
            name: object_value(row).get("expected")
            for name, row in object_value(receipt.get("targets")).items()
        } != expected_targets:
            raise ValueError("ASC_INSTALL_DEPLOYMENT_SUSPEND_RECEIPT_CHANGED")
        activation = activation_request(selected, configuration, receipt)
        stop = activation["snapshot"]["handover"]
        handover.validate(stop, docker, daemon_id)
        if action == "deployment-bootstrap-writers":
            observe(
                docker,
                "deployment-bootstrap-before-writers",
                lambda: initial_probe(
                    docker,
                    context,
                    configuration,
                    plan,
                    root,
                    bootstrap=object_value(value["bootstrap"]),
                ),
                lambda: docker.require_idle(),
            )
            handover.preserve(context / "bootstrap-suspended.json", receipt)
            proof = observe(
                docker,
                "deployment-bootstrap-writers",
                lambda: handover.stop_training_writers(
                    stop, docker, daemon_id, root, quiescence=training_guard()
                ),
                lambda: docker.require_idle(),
            )
            handover.preserve(writers_file, proof)
            return {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": docker.installation_id,
                "code": "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED",
                "writers": proof,
                "installation_ready": False,
                "queue_resumed": False,
            }
        observe(
            docker,
            "deployment-model-before-stop",
            lambda: initial_probe(docker, context, configuration, plan, root),
            lambda: docker.require_idle(),
        )
        handover.preserve(context / "suspended.json", receipt)
        observe(
            docker,
            "deployment-handover",
            lambda: handover.run(
                stop, docker, daemon_id, root, quiescence=training_guard()
            ),
            lambda: docker.require_idle(),
        )
        observe(
            docker,
            "deployment-cutover",
            lambda: snapshot.run(activation["snapshot"], docker, daemon_id, root),
            lambda: docker.require_idle(),
        )
        if (
            prepared.completed(selected["preparation"], docker, daemon_id, root)
            != configuration
        ):
            raise ValueError("ASC_INSTALL_DEPLOYMENT_CONFIGURATION_CHANGED")
        handover.preserve(completed, activation)
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
            "activation": activation,
            "installation_ready": False,
            "queue_resumed": False,
        }
