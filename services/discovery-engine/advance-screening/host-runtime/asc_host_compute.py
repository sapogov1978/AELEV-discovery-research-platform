"""Prepare the owner's Docker compute and privately obtain its native invitation."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_hardware as hardware
from asc_host_control import ControlRecovery
from asc_host_installation_state import object_value
from asc_host_native_bridge import Client
from asc_host_recovery import RecoveryOperator, require


def scoped_plan(document: dict[str, Any]) -> dict[str, Any]:
    """New model-only installs never reuse the control-plane operator volume."""
    plan = object_value(document["plan"])
    if "restore_image" in document:
        return plan  # Preserve an explicitly bound legacy control migration.
    compute = object_value(plan["compute"])
    key = str(plan["installation_id"]) + ":" + str(compute["project"])
    project = "asc-compute-op-" + hashlib.sha256(key.encode()).hexdigest()[:32]
    return {**plan, "control": {**object_value(plan["control"]), "project": project}}


def selected_image(
    client: RecoveryOperator, reference: str
) -> str:
    pinned = (
        re.fullmatch(
            r"(?:sha256:[a-f0-9]{64}|[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[a-f0-9]{64})",
            reference,
        )
        is not None
    )
    require(pinned, "ASC_INSTALL_COMPUTE_PINNED_IMAGE_REQUIRED")
    try:
        value = json.loads(
            client.command("image", "inspect", reference, "--format", "{{json .}}")
        )
    except ValueError as error:
        if (
            str(error) != "ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND"
            or not pinned
            or reference.startswith("sha256:")
        ):
            raise
        client.command("pull", reference)
        value = json.loads(
            client.command("image", "inspect", reference, "--format", "{{json .}}")
        )
    identifier = value.get("Id")
    require(
        isinstance(identifier, str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is not None
        and value.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.recovery-handoff")
        == "1"
        and value.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.compute-bootstrap")
        == "1",
        "ASC_INSTALL_COMPUTE_OPERATOR_PROTOCOL_MISMATCH",
    )
    return identifier


def prepare(
    root: Path,
    config: dict[str, Any],
    document_path: Path,
    *,
    expected_scope: tuple[str, str, str] | None = None,
) -> bytes:
    """Return private bytes directly to generation.prepare, never a manual file."""
    raw_request = artifacts.read_private(document_path, 262144)
    require(
        expected_scope is None
        or hashlib.sha256(raw_request).hexdigest() == expected_scope[2],
        "ASC_INSTALL_COMPUTE_REQUEST_CHANGED",
    )
    document = object_value(json.loads(raw_request))
    require(
        {"owner", "schema_version", "plan"} <= set(document)
        and not set(document)
        - {
            "owner",
            "schema_version",
            "plan",
            "restore_image",
            "bootstrap_channel",
            "recovery_image",
        }
        and document.get("owner") == "advance-screening"
        and type(document.get("schema_version")) is int
        and document["schema_version"] == 1,
        "ASC_INSTALL_COMPUTE_REQUEST_INVALID",
    )
    plan = scoped_plan(document)
    if "recovery_image" in document:
        require(
            isinstance(document["recovery_image"], str)
            and re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", document["recovery_image"])
            is not None,
            "ASC_INSTALL_RECOVERY_PINNED_IMAGE_REQUIRED",
        )
    require(
        config.get("host", {}).get("system") == "Darwin"
        and config.get("selection", {}).get("backend")
        == plan.get("compute", {}).get("backend")
        == "metal",
        "ASC_INSTALL_COMPUTE_NATIVE_SCOPE_INVALID",
    )
    installation = plan["installation_id"]
    require(
        isinstance(installation, str)
        and str(uuid.UUID(installation)) == installation
        and uuid.UUID(installation).int != 0,
        "ASC_INSTALL_COMPUTE_REQUEST_INVALID",
    )
    docker = shutil.which("docker") or ""
    require(
        bool(docker) and Path(docker).is_absolute(),
        "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED",
    )
    context = config["docker_context"]
    contexts: Any = json.loads(hardware.output([docker, "context", "inspect", context]))
    require(
        type(contexts) is list and len(contexts) == 1,
        "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED",
    )
    selected_context = object_value(cast(list[Any], contexts)[0])
    endpoint = selected_context["Endpoints"]["docker"]["Host"]
    # Inspecting a context is local; never contact a context-selected remote
    # daemon or inherit host credentials before the own endpoint is validated.
    require(
        isinstance(endpoint, str)
        and endpoint.startswith("unix:///")
        and not any(c in endpoint for c in "\r\n\x00"),
        "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED",
    )
    info = json.loads(
        hardware.output([docker, "--host", endpoint, "info", "--format", "{{json .}}"])
    )
    require(info.get("OSType") == "linux", "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED")
    require(
        expected_scope is None or info.get("ID") == expected_scope[0],
        "ASC_INSTALL_COMPUTE_DAEMON_CHANGED",
    )
    cache = artifacts.owner_root(root / "compute-installer")
    client = RecoveryOperator(
        endpoint=endpoint,
        daemon_id=info["ID"],
        project=plan["control"]["project"],
        cache=cache,
        docker=docker,
    )
    image = selected_image(
        client,
        plan["images"]["installer"],
    )
    require(
        expected_scope is None or image == expected_scope[1],
        "ASC_INSTALL_COMPUTE_OPERATOR_CHANGED",
    )
    actor = ControlRecovery(client, installation, image)
    with artifacts.instance_lock(cache, "control-installation.lock"):
        actor.ensure_operator()
        report = actor.stage(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "action": "compute-prepare",
                "plan": plan,
                "release": {
                    "engine_digest": config["binary_digest"],
                    "backend_port": config["port"],
                },
                **(
                    {"bootstrap_channel": document["bootstrap_channel"]}
                    if "bootstrap_channel" in document
                    else {}
                ),
            }
        )
        require(
            report.get("code")
            == "ASC_INSTALL_COMPUTE_RUNTIME_STARTED_NATIVE_BINDING_REQUIRED"
            and report.get("runtime_started") is True
            and report.get("weights_prepared") is True
            and report.get("model_ready") is False
            and report.get("installation_ready") is False
            and report.get("queue_resumed") is False
            and report.get("compute_project") == plan["compute"]["project"],
            "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
        )
        return export(client, installation, config, root, report)


def export(
    client: RecoveryOperator,
    installation: str,
    config: dict[str, Any],
    root: Path,
    report: dict[str, Any],
) -> bytes:
    """A short lived read-only helper sees only the exact own compute volume."""
    project = report["compute_project"]
    native = report["native_plan"]
    require(
        type(native) is dict
        and native.get("installation_id") == installation
        and native.get("engine_digest") == config["binary_digest"]
        and native.get("model_digest") == config["model_digest"]
        and native.get("backend_port") == config["port"]
        and report.get("state_volume") == project + "_compute-state",
        "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
    )
    volume = report["state_volume"]
    image = report["images"]["compute"]
    require(
        re.fullmatch(r"sha256:[a-f0-9]{64}", image) is not None,
        "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
    )
    scope = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": installation,
        "io.aelev.project": project,
        "io.aelev.role": "compute-state",
    }

    def verify() -> None:
        require(
            client.command("info", "--format", "{{.ID}}").decode().strip()
            == client.daemon,
            "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
        )
        value = json.loads(
            client.command("volume", "inspect", volume, "--format", "{{json .}}")
        )
        selected = json.loads(
            client.command("image", "inspect", image, "--format", "{{json .}}")
        )
        require(
            value.get("Labels") == scope
            and value.get("Driver") == "local"
            and value.get("Scope") == "local"
            and value.get("Options") in (None, {})
            and selected.get("Id") == image
            and selected.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.compute-bootstrap")
            == "1",
            "ASC_INSTALL_COMPUTE_PRIVATE_SCOPE_INVALID",
        )

    verify()
    name = project + "-asc-native-invitation-" + uuid.uuid4().hex[:12]
    command = [
        client.docker,
        "--host",
        client.endpoint,
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--log-driver",
        "none",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        "10001:10001",
        "--memory",
        "256m",
        "--pids-limit",
        "32",
        "--label",
        "io.aelev.owner=advance-screening",
        "--label",
        "io.aelev.installation=" + installation,
        "--label",
        "io.aelev.project=" + project,
        "--label",
        "io.aelev.role=native-invitation-export",
        "--mount",
        "type=volume,source=" + volume + ",target=/var/lib/aelev-compute,readonly",
        "--entrypoint",
        "python",
        image,
        "-m",
        "advance_screening.installation_native",
        "--export",
        "--root",
        "/var/lib/aelev-compute",
    ]
    # No outer kill/timeout can release an operator while its private reader is
    # still active. No stderr/body is copied into an operator report or log.
    raw = client.runner(command, json.dumps(native, sort_keys=True).encode(), None)
    require(0 < len(raw) <= 65536, "ASC_INSTALL_COMPUTE_INVITATION_INVALID")
    invitation = json.loads(raw)
    Client(
        root,
        {**config, "native_compute": True},
        str(uuid.uuid4()),
        invitation=invitation,
    )
    verify()
    return raw
