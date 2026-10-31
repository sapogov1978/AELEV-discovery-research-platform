"""One host entry for an approved model installation, never the control service."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_hardware as hardware
from asc_host_compute import scoped_plan, selected_image
from asc_host_control import ControlRecovery
from asc_host_installation_state import object_value
from asc_host_recovery import PIPES, RecoveryOperator, require


def request(path: Path) -> dict[str, Any]:
    value = object_value(json.loads(artifacts.read_private(path, 524288)))
    require(
        {"owner", "schema_version", "plan"} <= set(value)
        and not set(value)
        - {
            "owner",
            "schema_version",
            "plan",
            "bootstrap_channel",
            "restore_image",
            "recovery_image",
        }
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1,
        "ASC_INSTALL_COMPUTE_REQUEST_INVALID",
    )
    object_value(value["plan"])
    if "recovery_image" in value:
        require(
            isinstance(value["recovery_image"], str)
            and re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", value["recovery_image"])
            is not None,
            "ASC_INSTALL_RECOVERY_PINNED_IMAGE_REQUIRED",
        )
    return value


def local_endpoint(docker: str, system: str) -> str:
    """Inspect locally before contacting the selected daemon; reject remote TCP."""
    context = hardware.output([docker, "context", "show"])
    raw: Any = json.loads(hardware.output([docker, "context", "inspect", context]))
    require(
        isinstance(raw, list) and len(cast(list[Any], raw)) == 1,
        "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED",
    )
    selected = object_value(cast(list[Any], raw)[0])
    endpoint = selected["Endpoints"]["docker"]["Host"]
    require(
        isinstance(endpoint, str)
        and (
            (system == "Windows" and endpoint in PIPES)
            or (
                system != "Windows"
                and re.fullmatch(r"unix:///[^,\r\n\x00]+", endpoint) is not None
            )
        ),
        "ASC_INSTALL_COMPUTE_LOCAL_DOCKER_REQUIRED",
    )
    return endpoint


def register_recovery(
    value: dict[str, Any],
    root: Path,
    client: RecoveryOperator,
    plan: dict[str, Any],
    report: dict[str, Any],
) -> dict[str, Any]:
    """Wait for process health, not model readiness, then use the public operator."""
    runtime = object_value(report.get("runtime"))
    expected: dict[str, Any] = {
        "id": runtime.get("id"),
        "image": runtime.get("image"),
        "config_hash": runtime.get("config_hash"),
        "project": plan["compute"]["project"],
        "service": "advance-screening-compute-runtime",
    }
    raw_name: Any = runtime.get("name")
    require(
        all(
            isinstance(expected[k], str)
            and re.fullmatch(pattern, expected[k]) is not None
            for k, pattern in (
                ("id", r"[a-f0-9]{64}"),
                ("image", r"sha256:[a-f0-9]{64}"),
                ("config_hash", r"[a-f0-9]{64}"),
            )
        )
        and isinstance(raw_name, str)
        and re.fullmatch(r"aelev_[a-z0-9_]{1,248}", raw_name) is not None,
        "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
    )
    name = cast(str, raw_name)
    deadline = time.monotonic() + 180
    while True:
        row = object_value(
            json.loads(
                client.command(
                    "container", "inspect", expected["id"], "--format", "{{json .}}"
                )
            )
        )
        labels = row.get("Config", {}).get("Labels", {})
        require(
            row.get("Id") == expected["id"]
            and row.get("Image") == expected["image"]
            and row.get("Name") == "/" + name
            and all(
                labels.get("com.docker.compose." + k) == expected[f]
                for k, f in (
                    ("project", "project"),
                    ("service", "service"),
                    ("config-hash", "config_hash"),
                )
            )
            and labels.get("io.aelev.recovery.registration")
            == "unguarded-automatic-v1",
            "ASC_INSTALL_COMPUTE_RECOVERY_TARGET_CHANGED",
        )
        status = row.get("State", {})
        require(
            status.get("Running") is True
            and not status.get("Paused")
            and not status.get("Restarting")
            and not status.get("OOMKilled"),
            "ASC_INSTALL_COMPUTE_RECOVERY_PROCESS_UNAVAILABLE",
        )
        health = status.get("Health", {}).get("Status")
        if health == "healthy":
            break
        require(
            health == "starting" and time.monotonic() < deadline,
            "ASC_INSTALL_COMPUTE_RECOVERY_HEALTH_NOT_READY",
        )
        time.sleep(0.5)
    operator = RecoveryOperator(
        endpoint=client.endpoint,
        daemon_id=client.daemon,
        project=expected["project"],
        cache=root / "compute-installer/recovery-provider",
        docker=client.docker,
    )
    answer = operator.register_compute(
        {
            "schema_version": 1,
            "daemon_id": client.daemon,
            "action": "register",
            "targets": [{"name": name, "expected": expected}],
        },
        image=value["recovery_image"],
        state=root / "recovery",
    )
    target = answer["targets"][name]
    return {
        "registered": target["registration_complete"],
        "automatic": target["automatic_recovery"],
        "timer_active": answer["timer"]["active"],
        "blocked": target["blocked"],
        "code": target["code"],
    }


def container_install(
    value: dict[str, Any],
    root: Path,
    host: dict[str, Any],
    selection: dict[str, Any],
    *,
    no_start: bool,
) -> dict[str, Any]:
    plan = scoped_plan(value)
    backend = selection["backend"]
    require(
        backend in {"cpu", "cuda"}
        and plan.get("compute", {}).get("backend") == backend,
        "ASC_INSTALL_COMPUTE_APPROVED_BACKEND_DIFFERS",
    )
    if not no_start:
        reference = value.get("recovery_image")
        require(
            isinstance(reference, str)
            and re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", reference) is not None,
            "ASC_INSTALL_RECOVERY_PINNED_IMAGE_REQUIRED",
        )
    docker = shutil.which("docker") or ""
    require(
        bool(docker) and Path(docker).is_absolute(),
        "ASC_INSTALL_COMPUTE_DOCKER_REQUIRED",
    )
    endpoint = local_endpoint(docker, host["system"])
    info = object_value(
        json.loads(
            hardware.output(
                [docker, "--host", endpoint, "info", "--format", "{{json .}}"]
            )
        )
    )
    require(
        info.get("OSType") == "linux", "ASC_INSTALL_COMPUTE_LINUX_CONTAINERS_REQUIRED"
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
    metadata = object_value(
        json.loads(client.command("image", "inspect", image, "--format", "{{json .}}"))
    )
    require(
        metadata.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.compute-container")
        == "1",
        "ASC_INSTALL_COMPUTE_OPERATOR_PROTOCOL_MISMATCH",
    )
    payload = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "compute-prepare",
        "plan": plan,
        "release": {"gpu_id": selection["devices"][0]} if backend == "cuda" else {},
        "start": not no_start,
        **(
            {"bootstrap_channel": value["bootstrap_channel"]}
            if "bootstrap_channel" in value
            else {}
        ),
    }
    with artifacts.instance_lock(cache, "control-installation.lock"):
        actor = ControlRecovery(client, plan["installation_id"], image)
        actor.ensure_operator()
        report = actor.stage(payload)
        require(
            report.get("code")
            == (
                "ASC_INSTALL_COMPUTE_CONTAINER_PREPARED_NOT_STARTED"
                if no_start
                else "ASC_INSTALL_COMPUTE_CONTAINER_STARTED_READINESS_REQUIRED"
            )
            and report.get("installation_id") == plan["installation_id"]
            and report.get("compute_project") == plan["compute"]["project"]
            and report.get("runtime_started") is (not no_start)
            and report.get("weights_prepared") is True
            and report.get("model_ready") is False
            and report.get("installation_ready") is False
            and report.get("queue_resumed") is False,
            "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
        )
        require(
            isinstance(report.get("generation"), str)
            and re.fullmatch(r"[a-f0-9]{64}", report["generation"]) is not None,
            "ASC_INSTALL_COMPUTE_RECEIPT_INVALID",
        )
        # Only a safe receipt is stored on the host. Weights/keys/configuration
        # remain in owned Docker volumes; no bootstrap code enters a receipt.
        recovery_result = (
            register_recovery(value, root, client, plan, report)
            if not no_start
            else None
        )
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan["installation_id"],
            "compute_project": report["compute_project"],
            "generation": report["generation"],
            "backend": backend,
            "devices": selection["devices"],
            "runtime_started": report["runtime_started"],
            "model_ready": False,
            "installation_ready": False,
            "queue_resumed": False,
            "request_sha256": hashlib.sha256(
                json.dumps(plan, sort_keys=True).encode()
            ).hexdigest(),
            **({"recovery_registered": True} if not no_start else {}),
        }
        receipts = artifacts.owner_root(cache / "receipts")
        receipt = receipts / (
            report["generation"] + ("-prepared.json" if no_start else "-started.json")
        )
        if receipt.exists() or receipt.is_symlink():
            require(
                json.loads(artifacts.read_private(receipt)) == result,
                "ASC_INSTALL_COMPUTE_RECEIPT_CHANGED",
            )
        else:
            artifacts.save(receipt, result)
        answer = {
            **result,
            **({"recovery": recovery_result} if recovery_result is not None else {}),
        }
        logging.getLogger(__name__).info(json.dumps(answer))
        return answer


def install(args: argparse.Namespace) -> dict[str, Any] | None:
    value = request(args.request)
    host = hardware.inspect()
    selection = hardware.select_backend(host, args.backend)
    root = artifacts.owner_root(args.root)
    if selection["backend"] == "metal":
        import asc_host_install as native

        require(
            value["plan"].get("compute", {}).get("backend") == "metal",
            "ASC_INSTALL_COMPUTE_APPROVED_BACKEND_DIFFERS",
        )
        native_args = argparse.Namespace(
            root=root,
            backend="metal",
            port=18189,
            threads=2,
            memory_gib=8,
            model_directory=None,
            client_directory=root / "client",
            no_start=args.no_start,
            prepare_only=False,
            invitation=None,
            compute_request=args.request,
        )
        with artifacts.instance_lock(root, "install.lock"):
            native.install(native_args)
        return None
    return container_install(value, root, host, selection, no_start=args.no_start)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument(
        "--root", type=Path, default=Path.home() / ".aelev/advance-compute"
    )
    parser.add_argument(
        "--backend", choices=("auto", "cpu", "cuda", "metal"), default="auto"
    )
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        require(
            sys.version_info[:2] == (3, 13), "ASC_INSTALL_COMPUTE_PYTHON_313_REQUIRED"
        )
        require(
            platform.system() in {"Darwin", "Linux", "Windows"},
            "ASC_INSTALL_COMPUTE_HOST_UNSUPPORTED",
        )
        install(args)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        code = str(error)
        if (
            re.fullmatch(
                r"(?:ASC_INSTALL_|RECOVERY_|NVIDIA_|GPU_|HOST_|BOOTSTRAP_)[A-Z0-9_]{1,120}",
                code,
            )
            is None
        ):
            code = "ASC_INSTALL_COMPUTE_UNCONFIRMED"
        logging.getLogger(__name__).error(json.dumps({"code": code}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
