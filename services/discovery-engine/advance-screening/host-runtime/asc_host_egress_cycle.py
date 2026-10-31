"""Maintain the existing approval offline, then deliver only its public output."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import plistlib
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_egress as delivery
import asc_host_egress_binding as binding
import asc_host_egress_package as packages
from asc_host_recovery import RecoveryOperator, publish, require

ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def owner(client: RecoveryOperator, installation: str) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "project": client.project,
        "daemon_id": client.daemon,
    }


def load(path: Path, client: RecoveryOperator) -> tuple[dict[str, Any], str]:
    """Never substitute the current selector for an active task's pinned receipt."""
    artifacts.owner_root(client.cache, read_only=True)
    raw = delivery.read(path, 65536)
    value = delivery.object_value(json.loads(raw))
    require(
        set(value)
        == {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "binding",
            "provider_image_id",
            "scope_sha256",
            "source_task",
            "plan",
            "timer_changed",
            "installation_ready",
            "queue_resumed",
        },
        "ASC_INSTALL_EGRESS_BINDING_INVALID",
    )
    installation = value["installation_id"]
    require(
        isinstance(installation, str)
        and str(uuid.UUID(installation)) == installation
        and uuid.UUID(installation).int != 0
        and value["owner"] == "advance-screening"
        and value["schema_version"] == 1
        and type(value["schema_version"]) is int
        and value["code"] == "ASC_INSTALL_EGRESS_NATIVE_BINDING_PREPARED"
        and all(
            value[k] is False
            for k in ("timer_changed", "installation_ready", "queue_resumed")
        )
        and re.fullmatch(r"sha256:[a-f0-9]{64}", value["provider_image_id"]) is not None
        and re.fullmatch(r"[a-f0-9]{64}", value["scope_sha256"]) is not None,
        "ASC_INSTALL_EGRESS_BINDING_INVALID",
    )
    root = client.cache / ("egress-binding-" + installation)
    artifacts.check_private(root, directory=True)
    require(
        json.loads(delivery.read(root / "owner.json", 8192))
        == owner(client, installation),
        "ASC_INSTALL_EGRESS_BINDING_FOREIGN_STATE",
    )
    digest = hashlib.sha256(raw).hexdigest()
    require(
        path == root / ("generation-" + digest) / "binding.json"
        and binding.generation(root, digest) == value,
        "ASC_INSTALL_EGRESS_BINDING_CHANGED",
    )
    plan = delivery.object_value(value["plan"])
    delivery.validate(plan, client, verify_modules=False)
    exported = delivery.object_value(value["binding"])
    binding.bindings(exported, client, installation)
    require(
        plan["installation_id"] == installation
        and all(plan[k] == exported[k] for k in ("identity", "ca_sha256", "image_id")),
        "ASC_INSTALL_EGRESS_BINDING_INVALID",
    )
    source = delivery.object_value(value["source_task"])
    require(
        set(source) == {"path", "sha256", "definition_base64"},
        "ASC_INSTALL_EGRESS_TASK_INVALID",
    )
    definition = base64.b64decode(source["definition_base64"], validate=True)
    require(
        len(definition) <= 65536
        and hashlib.sha256(definition).hexdigest() == source["sha256"],
        "ASC_INSTALL_EGRESS_TASK_CHANGED",
    )
    task = delivery.object_value(plistlib.loads(definition))
    expected = [
        plan["provider_python"],
        str(Path(plan["provider_directory"]) / "renewal.py"),
        "once",
        "--state-directory",
        plan["provider_state"],
    ]
    label = (
        "com.aelev.egress-renewal."
        + hashlib.sha256(plan["provider_state"].encode()).hexdigest()[:16]
    )
    require(
        task.get("ProgramArguments") == expected
        and task.get("Label") == label
        and Path(source["path"]).is_absolute()
        and Path(source["path"]).name == label + ".plist",
        "ASC_INSTALL_EGRESS_TASK_INVALID",
    )
    return value, digest


def guard(value: dict[str, Any], client: RecoveryOperator) -> None:
    directory, _ = packages.cached(
        client, value["installation_id"], value["provider_image_id"]
    )
    plan = value["plan"]
    public = binding.describe(directory, Path(plan["provider_state"]))
    require(
        all(public[k] == plan[k] for k in ("identity", "ca_sha256"))
        and public["scope_sha256"] == value["scope_sha256"]
        and Path(public["certificate_path"])
        == Path(plan["client_directory"]) / "client.crt"
        and Path(public["ca_path"]) == Path(plan["client_directory"]) / "ca.crt"
        and Path(public["status_path"])
        == Path(plan["status_directory"]) / "status.json",
        "ASC_INSTALL_EGRESS_APPROVED_BINDING_CHANGED",
    )


def code(error: BaseException) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return "EGRESS_OBSERVATION_TIMEOUT"
    if isinstance(error, BlockingIOError):
        return "EGRESS_DELIVERY_BUSY"
    value = str(error).removeprefix("ASC_INSTALL_")
    return (
        value
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", value)
        else "EGRESS_CYCLE_UNCONFIRMED"
    )


def negative(plan: dict[str, Any], reason: str, stage: str, kind: str) -> bytes:
    now = time.time()
    return json.dumps(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan["installation_id"],
            "identity": plan["identity"],
            "ca_sha256": plan["ca_sha256"],
            "certificate_base64": None,
            "server_status": None,
            "client_status": {
                "schema_version": 1,
                "healthy": False,
                "checked_at": now,
                "code": reason,
                "stage": stage,
                "last_failure_at": now,
                "last_failure_code": reason,
                "last_failure_stage": stage,
                "last_failure_type": kind,
            },
        },
        sort_keys=True,
    ).encode()


def state_root(client: RecoveryOperator, installation: str) -> Path:
    root = client.cache / ("egress-cycle-" + installation)
    if not root.exists():
        root.mkdir(mode=0o700)
        artifacts.private(root, directory=True)
    artifacts.check_private(root, directory=True)
    require(
        (root / "owner.json").exists() or not any(root.iterdir()),
        "ASC_INSTALL_EGRESS_CYCLE_FOREIGN_STATE",
    )
    publish(
        root / "owner.json",
        json.dumps(owner(client, installation), sort_keys=True).encode(),
    )
    packages.synchronize(root)
    packages.synchronize(client.cache)
    return root


def save(root: Path, state: dict[str, Any], phase: str) -> None:
    state.update(phase=phase, checked_at=time.time())
    artifacts.save(root / "status.json", state)
    packages.synchronize(root)


def pending(
    plan: dict[str, Any], client: RecoveryOperator, name: str, operation: str | None
) -> bool:
    """An unobserved helper is not permission to stop it or start a second writer."""
    delivery.target(plan, client)
    found = (
        client.command(
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            "name=^/" + name + "$",
            "--format",
            "{{.ID}}",
        )
        .decode()
        .splitlines()
    )
    require(len(found) <= 1, "ASC_INSTALL_EGRESS_DELIVERY_AMBIGUOUS")
    if not found:
        return False
    shell: dict[str, Any] = json.loads(
        client.command("container", "inspect", found[0], "--format", "{{json .}}")
    )
    labels = shell.get("Config", {}).get("Labels", {})
    host = shell.get("HostConfig", {})
    mounts = shell.get("Mounts", [])
    require(
        re.fullmatch(r"[a-f0-9]{64}", found[0]) is not None
        and shell.get("Id") == found[0]
        and shell.get("Name") == "/" + name
        and shell.get("Image") == plan["image_id"]
        and isinstance(operation, str)
        and re.fullmatch(r"[a-f0-9]{64}", operation) is not None
        and all(
            labels.get(k) == v
            for k, v in {
                "io.aelev.owner": "advance-screening",
                "io.aelev.project": client.project,
                "io.aelev.installation": plan["installation_id"],
                "io.aelev.role": "egress-delivery",
                "io.aelev.egress.operation": operation,
            }.items()
        )
        and shell.get("Config", {}).get("User") == "10001:10001"
        and shell.get("Config", {}).get("Entrypoint") == ["python"]
        and shell.get("Config", {}).get("Cmd")
        == ["-m", "advance_screening.installation_egress_delivery"]
        and host.get("ReadonlyRootfs") is True
        and host.get("NetworkMode") == "none"
        and host.get("AutoRemove") is True
        and host.get("RestartPolicy", {}).get("Name") == "no"
        and not host.get("Privileged")
        and not host.get("Binds")
        and len(mounts) == 2
        and {
            (m.get("Type"), m.get("Name"), m.get("Destination"), m.get("RW"))
            for m in mounts
        }
        == {
            ("volume", client.project + "_" + r, "/var/lib/aelev-" + r, True)
            for r in ("egress", "egress-status")
        },
        "ASC_INSTALL_EGRESS_DELIVERY_SCOPE_CHANGED",
    )
    return True


def run(path: Path, client: RecoveryOperator) -> dict[str, Any]:
    value, digest = load(path, client)
    plan, installation = value["plan"], value["installation_id"]
    root = state_root(client, installation)
    with artifacts.instance_lock(root, "cycle.lock"):
        previous: dict[str, Any] = (
            delivery.object_value(json.loads(delivery.read(root / "status.json", 8192)))
            if (root / "status.json").exists()
            else {}
        )
        require(
            (
                not previous
                or all(
                    previous.get(k) == v for k, v in owner(client, installation).items()
                )
            ),
            "ASC_INSTALL_EGRESS_CYCLE_FOREIGN_STATE",
        )
        state: dict[str, Any] = {
            **owner(client, installation),
            "generation": digest,
            "renewal_succeeded": False,
            "delivery_succeeded": False,
            "renewal_code": None,
            "delivery_code": None,
            "queue_resumed": False,
            "rights_changed": False,
        }
        for key in (
            "last_failure_at",
            "last_failure_code",
            "last_failure_stage",
            "last_failure_type",
            "delivery_operation_sha256",
        ):
            if key in previous:
                state[key] = previous[key]

        def failure(error: BaseException, stage: str) -> str:
            reason = code(error)
            state.update(
                last_failure_at=time.time(),
                last_failure_code=reason,
                last_failure_stage=stage,
                last_failure_type=type(error).__name__,
            )
            return reason

        stage = "GUARD"
        save(root, state, "GUARDING")
        try:
            guard(value, client)
            stage = "RENEWAL"
            save(root, state, "RENEWING")
            payload = delivery.renew(plan, client)
            report = json.loads(payload)["client_status"]
            state["renewal_succeeded"] = report.get("healthy") is True
            state["renewal_code"] = code(
                ValueError(report.get("code", "EGRESS_RENEWAL_UNCONFIRMED"))
            )
            if not state["renewal_succeeded"]:
                failure(ValueError(state["renewal_code"]), stage)
        except ERRORS as error:
            state["renewal_code"] = failure(error, stage)
            payload = negative(plan, state["renewal_code"], stage, type(error).__name__)
        save(
            root, state, "RENEWED" if state["renewal_succeeded"] else "RENEWAL_BLOCKED"
        )
        try:
            # A long installation lock may delay Docker delivery, never the
            # original PKI maintenance above. Both locks are nonblocking.
            with artifacts.instance_lock(client.cache, "control-installation.lock"):
                name = (
                    client.project
                    + "-asc-egress-delivery-"
                    + installation.replace("-", "")
                )
                require(
                    not pending(
                        plan, client, name, state.get("delivery_operation_sha256")
                    ),
                    "ASC_INSTALL_EGRESS_DELIVERY_PENDING",
                )
                state["delivery_operation_sha256"] = hashlib.sha256(payload).hexdigest()
                save(root, state, "DELIVERING")
                delivery.deliver(plan, client, payload, name=name, timeout=60)
                state.update(
                    delivery_succeeded=True, delivery_code="EGRESS_DELIVERY_VERIFIED"
                )
        except ERRORS as error:
            state["delivery_code"] = failure(error, "DELIVERY")
        save(
            root,
            state,
            (
                "COMPLETE"
                if state["renewal_succeeded"] and state["delivery_succeeded"]
                else "BLOCKED"
            ),
        )
        return state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True, type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--docker")
    args = parser.parse_args()
    try:
        raw = json.loads(delivery.read(args.binding, 65536))
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=raw["plan"]["daemon_id"],
            project=raw["plan"]["project"],
            cache=args.cache,
            docker=args.docker,
        )
        result = run(args.binding, client)
        sys.stdout.write(
            json.dumps(
                {
                    k: result[k]
                    for k in (
                        "owner",
                        "schema_version",
                        "installation_id",
                        "phase",
                        "checked_at",
                        "renewal_succeeded",
                        "delivery_succeeded",
                        "renewal_code",
                        "delivery_code",
                        "queue_resumed",
                        "rights_changed",
                    )
                },
                sort_keys=True,
            )
            + "\n"
        )
        if result["phase"] != "COMPLETE":
            raise SystemExit(1)
    except ERRORS as error:
        sys.stderr.write(json.dumps({"code": code(error)}) + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
