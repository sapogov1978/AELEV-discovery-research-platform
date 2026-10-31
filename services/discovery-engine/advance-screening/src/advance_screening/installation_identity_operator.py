"""Connect an exact own identity to the existing public SPIRE installer."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import sys
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .events import object_value
from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_handover import preserve
from .installation_identity_client import configure_client, stage
from .installation_identity_import import decode as decode_bootstrap
from .installation_journal import load, reason
from .installation_operator import observe, operation
from .installation_plan import Plan
from .installation_spire import parameters, prepare
from .json_codec import encode
from .workload_identity import identity


def run(
    document: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Install, export or privately import one exact own workload identity."""
    action = document.get("action", "install")
    remote = action in {"import-bootstrap", "existing-agent"}
    if (
        set(document)
        not in (
            {"owner", "schema_version", "plan", "role"},
            {"owner", "schema_version", "plan", "role", "action"},
            {"owner", "schema_version", "plan", "role", "action", "bootstrap"},
        )
        or action
        not in {
            "install",
            "export-bootstrap",
            "import-bootstrap",
            "prepare-bootstrap",
            "existing-agent",
        }
        or (action == "import-bootstrap") != ("bootstrap" in document)
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or document["role"] not in {"control", "compute"}
    ):
        raise ValueError("ASC_INSTALL_SPIRE_REQUEST_INVALID")
    try:
        plan = Plan.model_validate(document["plan"])
    except ValidationError:
        raise ValueError("ASC_INSTALL_PLAN_INVALID") from None
    role = document["role"]
    if (
        docker.project != plan.control.project
        or docker.installation_id != plan.installation_id
    ):
        raise ValueError("ASC_INSTALL_SPIRE_TASK_SCOPE_INVALID")
    images: dict[str, str] = {}
    for name, entrypoint in (
        ("installer", ["python", "-m", "advance_screening.installation_pairing"]),
        ("spire_runtime", ["python", "-m", "aelev_spire"]),
        ("spire_operator", ["python", "-m", "aelev_spire.installation"]),
    ):
        identifier = docker.image(
            getattr(plan.images, name), production=plan.environment == "production"
        )
        image = docker.inspect("image", identifier)
        if image is None or image.get("Id") != identifier:
            raise ValueError("ASC_INSTALL_SPIRE_IMAGE_UNCONFIRMED")
        configuration = image.get("Config", {})
        if name == "installer":
            valid = (
                configuration.get("Labels", {}).get("io.aelev.asc.installation-helper")
                == "1"
                and configuration.get("Labels", {}).get(
                    "io.aelev.asc.identity-installation"
                )
                == "2"
                and (
                    not remote
                    or configuration.get("Labels", {}).get(
                        "io.aelev.asc.identity-import"
                    )
                    == "1"
                )
            )
        else:
            valid = configuration.get("Entrypoint") == entrypoint
            if name == "spire_operator" and action in {
                "export-bootstrap",
                "import-bootstrap",
                "prepare-bootstrap",
            }:
                valid = (
                    valid
                    and configuration.get("Labels", {}).get(
                        "io.aelev.spire.bootstrap-export"
                    )
                    == "1"
                )
        if not valid:
            raise ValueError("ASC_INSTALL_SPIRE_IMAGE_UNCONFIRMED")
        images[name] = identifier
    if not remote:
        docker.spire_resource(plan.spire.project, "installer")
    with operation(docker, daemon_id, root):
        parent = reserve_root(
            root / "workload-identities" / role,
            "installer-control",
            plan.installation_id,
        )
        selection = {
            "plan": plan.public(),
            "role": role,
            "images": images,
            "daemon_id": daemon_id,
        }
        if remote:
            selection["bootstrap_import"] = True
        context = reserve_root(
            parent / hashlib.sha256(encode(selection)).hexdigest(),
            "installer-control",
            plan.installation_id,
        )
        preserve(
            context / "selection.json",
            selection,
        )
        prepare(parameters(plan), context / "registration")
        request_bytes = (context / "registration" / role / "request.json").read_bytes()
        request = object_value(json.loads(request_bytes))
        preserve(
            parent / "identity-scope.json",
            {
                "request": request,
                "daemon_id": daemon_id,
                "agent_project": plan.agent_project(role),
            },
        )
        source_role = "spire-" + role + "-request"
        volume, payload = stage(
            docker, images["installer"], source_role, {"request.json": request_bytes}
        )
        material_checks = [(volume, source_role, payload)]
        if action == "import-bootstrap":
            bootstrap_files = decode_bootstrap(document["bootstrap"], request)
            bootstrap_role = "spire-" + role + "-bootstrap"
            bootstrap_volume, bootstrap_payload = stage(
                docker, images["installer"], bootstrap_role, bootstrap_files
            )
            material_checks.append(
                (bootstrap_volume, bootstrap_role, bootstrap_payload)
            )

        def confirm() -> None:
            if not remote:
                docker.spire_resource(plan.spire.project, "installer")
            if (
                context / "registration" / role / "request.json"
            ).read_bytes() != request_bytes:
                raise ValueError("ASC_INSTALL_SPIRE_REQUEST_CHANGED")
            for checked_volume, checked_role, checked_payload in material_checks:
                docker.require_owned("volume", checked_volume, checked_role)
                verified = object_value(
                    json.loads(
                        docker.task(
                            image_id=images["installer"],
                            module="advance_screening.installation_material",
                            arguments=["verify", "--root", "/var/lib/aelev-material"],
                            payload=checked_payload,
                            volumes=[
                                (
                                    checked_volume,
                                    checked_role,
                                    "/var/lib/aelev-material",
                                    True,
                                )
                            ],
                        )
                    )
                )
                if verified.get("ready") is not True:
                    raise ValueError("ASC_INSTALL_SPIRE_REQUEST_CHANGED")

        def invoke(action: str) -> dict[str, Any]:
            raw = docker.spire_task(
                plan,
                role=role,
                action=action,
                operation_id=request["operation_id"],
                images=images,
                daemon_id=daemon_id,
            )
            return (
                object_value(json.loads(raw))
                if action in {"verify", "export-bootstrap"}
                else {}
            )

        if action in {"export-bootstrap", "prepare-bootstrap"}:
            if action == "prepare-bootstrap":
                observe(
                    docker,
                    "spire-" + role + "-authorize-bootstrap",
                    lambda: invoke("authorize"),
                    confirm,
                )
            # Never authorize on this path: an unknown, expired or revoked
            # initial permission must be rejected by its canonical owner.
            exported = observe(
                docker,
                "spire-" + role + "-export-bootstrap",
                lambda: invoke("export-bootstrap"),
                confirm,
            )
            expected = {
                "owner": "infrastructure-spire",
                "schema_version": 1,
                "phase": "EXPORTED",
                "operation_id": request["operation_id"],
                "node_id": request["node_id"],
                "resource_owner": "advance-screening",
                "request_digest": hashlib.sha256(
                    json.dumps(request, sort_keys=True).encode()
                ).hexdigest(),
                "export_volume": plan.spire.project
                + "_bootstrap-export-"
                + request["operation_id"],
                "export_directory": "package",
            }
            expires = exported.get("expires_at")
            if (
                set(exported) != {*expected, "expires_at"}
                or any(exported.get(k) != v for k, v in expected.items())
                or type(exported.get("schema_version")) is not int
                or not isinstance(expires, float | int)
                or isinstance(expires, bool)
                or not math.isfinite(expires)
                or time.time() >= expires
            ):
                raise ValueError("ASC_INSTALL_SPIRE_EXPORT_UNCONFIRMED")
            confirm()
            return {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": plan.installation_id,
                "role": role,
                "code": "ASC_INSTALL_SPIRE_BOOTSTRAP_EXPORTED_NOT_DEPLOYED",
                "bootstrap": exported,
                "identity_ready": False,
                "runtime_switched": False,
                "queue_resumed": False,
            }

        # Provider journals are the sole owner of token/entry/node intents. A
        # repeated authorize checks revocation before an existing agent is used.
        if remote:
            agent_installer = plan.agent_project(role) + "_installer"
            if (
                action == "existing-agent"
                and docker.inspect("volume", agent_installer) is None
            ):
                raise ValueError("ASC_INSTALL_SPIRE_EXISTING_AGENT_REQUIRED")
            repeated = False
            if docker.inspect("volume", agent_installer) is not None:
                try:
                    observe(
                        docker,
                        "spire-" + role + "-agent-existing",
                        lambda: invoke("agent-existing"),
                        confirm,
                    )
                    repeated = True
                except ValueError as error:
                    if (
                        action == "existing-agent"
                        or str(error)
                        != "ASC_INSTALL_SPIRE_INSTALL_INITIAL_PLAN_REQUIRED"
                    ):
                        raise
            if not repeated:
                observe(
                    docker,
                    "spire-" + role + "-agent-import",
                    lambda: invoke("agent-import"),
                    confirm,
                )
        else:
            for step in ("authorize", "agent"):
                observe(
                    docker,
                    "spire-" + role + "-" + step,
                    lambda step=step: invoke(step),
                    confirm,
                )
        result = observe(
            docker, "spire-" + role + "-verify", lambda: invoke("verify"), confirm
        )
        expected = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "environment": plan.environment,
            "role": role,
            "spiffe_id": identity(plan.spire.trust_domain, role, plan.installation_id),
            "identity_ready": True,
            "peer_connection_verified": False,
        }
        if (
            result != expected
            or type(result.get("schema_version")) is not int
            or result.get("identity_ready") is not True
            or result.get("peer_connection_verified") is not False
        ):
            raise ValueError("ASC_INSTALL_SPIRE_IDENTITY_UNCONFIRMED")
        confirm()
        client = None
        if role == "control":
            client = observe(
                docker,
                "spire-control-client-configuration",
                lambda: configure_client(plan, docker, images["installer"]),
                confirm,
            )
            preserve(context / "client-configuration.json", client)
        report = {
            **result,
            "code": "ASC_INSTALL_SPIRE_AGENT_READY_NOT_DEPLOYED",
            "agent_project": plan.agent_project(role),
            "svid_volume": plan.agent_project(role) + "_svid",
            "operation_id": request["operation_id"],
            "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
            "client_configuration_ready": client is not None,
            "runtime_switched": False,
            "queue_resumed": False,
        }
        if remote:
            report["bootstrap_imported"] = True
            report["code"] = "ASC_INSTALL_SPIRE_IMPORTED_AGENT_READY_NOT_DEPLOYED"
        preserve(context / "result.json", report)
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--request", type=Path)
    source.add_argument("--stdin", action="store_true")
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        if args.stdin:
            raw = sys.stdin.buffer.read(524289)
            if len(raw) > 524288:
                raise ValueError("ASC_INSTALL_SPIRE_REQUEST_INVALID")
            document = object_value(json.loads(raw))
        else:
            document = object_value(load(args.request, 524288))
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
