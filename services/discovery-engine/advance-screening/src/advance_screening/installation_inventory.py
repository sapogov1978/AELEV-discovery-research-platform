"""Read-only exact-instance inventory before an existing installation is moved."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from .installation_docker import Docker
from .installation_files import atomic
from .installation_journal import load, reason
from .installation_scope import ROLES, SQL_ROLES
from .json_codec import encode

PUBLIC_ENV = {
    "MODE",
    "ENVIRONMENT",
    "LOG_LEVEL",
    "HEALTH_ROLE",
    "MODEL_DIGEST",
    "MODEL_FILE",
    "QWEN_ROOT",
    "QWEN_SOCKET",
    "DATABASE_URL_FILE",
    "OIDC_ISSUER",
    "OIDC_JWKS_URL",
    "OIDC_AUDIENCE",
    "OIDC_CLIENT_ID",
    "OIDC_CA_FILE",
    "KAFKA_BOOTSTRAP_SERVERS",
    "KAFKA_SECURITY_PROTOCOL",
    "KAFKA_CA_FILE",
    "KAFKA_CLIENT_CERT_FILE",
    "KAFKA_CLIENT_KEY_FILE",
    "EGRESS_GATEWAY_URL",
    "EGRESS_CA_FILE",
    "EGRESS_CERT_FILE",
    "EGRESS_KEY_FILE",
    "EGRESS_STATUS_FILE",
    "SQL_RENEWAL_STATUS_FILE",
    "TELEMETRY_RENEWAL_STATUS_FILE",
    "OTLP_HTTP_ENDPOINT",
    "TELEMETRY_CA_FILE",
    "TELEMETRY_CLIENT_CERT_FILE",
    "TELEMETRY_CLIENT_KEY_FILE",
    "TRAINING_REQUEST_ROOT",
    "TRAINING_RESULT_ROOT",
    "LORA_VALIDATION_CONFIRMED",
    "DELIVERY_RETRY_SECONDS",
} | {
    "PRESENTATION_UI_" + name
    for name in (
        "URL",
        "IDENTITY_URL",
        "REALM",
        "CLIENT_ID",
        "AUDIENCE",
        "MODULE_ID",
        "PUBLIC_URL",
        "SWAGGER_URL",
        "DESCRIPTION_REVISION",
        "INTERVAL_SECONDS",
        "TIMEOUT_SECONDS",
    )
}
TARGETS = {
    "/run/secrets/database",
    "/run/secrets/identity/ca.crt",
    "/run/secrets/identity",
    "/run/secrets/telemetry/client",
    "/run/secrets/telemetry/sender",
    "/run/secrets/egress",
    "/run/secrets/status",
    "/run/secrets/kafka",
    "/run/egress-status",
    "/run/sql-renewal",
    "/run/telemetry-renewal",
    "/run/model",
    "/run/qwen",
    "/run/qwen/svid",
    "/run/qwen-socket",
    "/run/training/requests",
    "/run/training/results",
    "/var/lib/aelev-status",
    "/var/lib/delivery",
    "/etc/aelev",
    "/etc/nginx/conf.d",
    "/run/aelev-ui",
    "/run/secrets/frontend",
}
WRITABLE = {"/var/lib/aelev-status", "/var/lib/delivery", "/run/training/requests"}


def public_environment(values: list[str]) -> dict[str, str]:
    """Never retain raw Env, DB URLs, passwords, tokens or unrecognised values."""
    selected: dict[str, str] = {}
    seen: set[str] = set()
    for item in values:
        key, separator, value = item.partition("=")
        if not separator or key in seen:
            raise ValueError("ASC_INSTALL_INVENTORY_ENV_INVALID")
        seen.add(key)
        if (
            not key.startswith("AELEV_ASC_")
            or key.removeprefix("AELEV_ASC_") not in PUBLIC_ENV
        ):
            continue
        parsed = urlsplit(value) if "://" in value else None
        if (
            len(value) > 2048
            or any(c in value for c in "\r\n\x00")
            or (
                parsed is not None
                and (
                    parsed.username
                    or parsed.password
                    or parsed.query
                    or parsed.fragment
                )
            )
        ):
            raise ValueError("ASC_INSTALL_INVENTORY_PUBLIC_VALUE_INVALID")
        selected[key] = value
    return selected


def container(
    record: dict[str, Any],
    target: dict[str, str],
    project: str,
    *,
    stopped: bool = False,
) -> dict[str, Any]:
    """The operator-approved exact instance is evidence, not its friendly name."""
    role = target["role"]
    config: dict[str, Any] = record["Config"]
    state: dict[str, Any] = record["State"]
    host: dict[str, Any] = record["HostConfig"]
    labels: dict[str, Any] = config.get("Labels") or {}
    if (
        record["Id"] != target["container_id"]
        or record["Image"] != target["image_id"]
        or labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != "advance-screening-" + role
        or labels.get("io.aelev.owner", "advance-screening") != "advance-screening"
    ):
        raise ValueError("ASC_INSTALL_INVENTORY_INSTANCE_MISMATCH")
    if (
        state.get("Running") is not (not stopped)
        or state.get("Paused") is not False
        or state.get("Restarting") is not False
        or state.get("OOMKilled") is not False
        or not state.get("StartedAt")
        or host.get("Privileged") is not False
        or host.get("ReadonlyRootfs") is not True
        or host.get("NetworkMode") == "host"
    ):
        raise ValueError("ASC_INSTALL_INVENTORY_RUNTIME_UNSAFE")
    if stopped and (
        state.get("Status") != "exited"
        or type(state.get("ExitCode")) is not int
        or state["ExitCode"] != 0
        or state.get("Error") != ""
        or host.get("RestartPolicy") != {"Name": "no", "MaximumRetryCount": 0}
    ):
        raise ValueError("ASC_INSTALL_STATE_WRITER_NOT_QUIESCED")
    entrypoint: list[str] = config.get("Entrypoint") or []
    command: list[str] = config.get("Cmd") or []
    effective = entrypoint + command
    if role in SQL_ROLES:
        allowed = ["python", "-m", "advance_screening.runtime", role]
    elif role == "status-publisher":
        allowed = ["python", "-m", "advance_screening.status_publisher", "run"]
    elif role == "telemetry-sender":
        allowed = [
            "python",
            "/opt/aelev/delivery.py",
            "run",
            "--config",
            "/etc/aelev/sender.local.json",
        ]
    else:
        allowed = ["/docker-entrypoint.sh", "nginx", "-g", "daemon off;"]
    if effective != allowed:
        raise ValueError("ASC_INSTALL_INVENTORY_COMMAND_CHANGED")
    mounts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in record["Mounts"]:
        destination = item["Destination"]
        if (
            destination not in TARGETS
            or destination in seen
            or item["Type"] not in {"volume", "bind"}
            or type(item["RW"]) is not bool
            or item["RW"]
            and destination not in WRITABLE
        ):
            raise ValueError("ASC_INSTALL_INVENTORY_MOUNT_UNSAFE")
        seen.add(destination)
        source = item.get("Name") if item["Type"] == "volume" else item["Source"]
        if not isinstance(source, str) or not source or "\x00" in source:
            raise ValueError("ASC_INSTALL_INVENTORY_MOUNT_UNSAFE")
        mounts.append(
            {
                "type": item["Type"],
                "source": source,
                "target": destination,
                "read_only": not item["RW"],
            }
        )
    environment = public_environment(config.get("Env") or [])
    if role in SQL_ROLES and (
        environment.get("AELEV_ASC_MODE") != "SERVICE"
        or not environment.get("AELEV_ASC_DATABASE_URL_FILE")
    ):
        raise ValueError("ASC_INSTALL_INVENTORY_DATABASE_FILE_REQUIRED")
    return {
        **target,
        "name": record["Name"],
        "started_at": state["StartedAt"],
        "restart_count": record["RestartCount"],
        "restart_policy": host["RestartPolicy"],
        "environment": environment,
        "mounts": sorted(mounts, key=lambda m: m["target"]),
        "ports": host.get("PortBindings") or {},
    }


def discover(docker: Docker) -> dict[str, Any]:
    """Derive the normal exact-ID request; do not create a second inventory."""
    targets: list[dict[str, Any]] = []
    for role in sorted(ROLES):
        identifier = docker.predecessor_id(role)
        raw = docker.inspect("container", identifier)
        if raw is None:
            raise ValueError("ASC_INSTALL_INVENTORY_CONTAINER_CHANGED")
        targets.append(
            {"role": role, "container_id": identifier, "image_id": raw.get("Image")}
        )
    return collect(
        docker,
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "project": docker.project,
            "installation_id": docker.installation_id,
            "targets": targets,
        },
    )


def collect(docker: Docker, request: dict[str, Any]) -> dict[str, Any]:
    """No exec, mount, secret read, SQL connection or mutating Docker action."""
    if (
        set(request)
        != {"owner", "schema_version", "project", "installation_id", "targets"}
        or request["owner"] != "advance-screening"
        or type(request["schema_version"]) is not int
        or request["schema_version"] != 1
        or request["project"] != docker.project
        or request["installation_id"] != docker.installation_id
    ):
        raise ValueError("ASC_INSTALL_INVENTORY_SCOPE_INVALID")
    raw_targets = request["targets"]
    if not isinstance(raw_targets, list):
        raise ValueError("ASC_INSTALL_INVENTORY_TARGETS_INVALID")
    targets = cast(list[Any], raw_targets)
    if not 9 <= len(targets) <= 64:
        raise ValueError("ASC_INSTALL_INVENTORY_TARGETS_INVALID")
    identities: set[str] = set()
    roles: set[str] = set()
    validated: list[dict[str, str]] = []
    for raw in targets:
        if not isinstance(raw, dict):
            raise ValueError("ASC_INSTALL_INVENTORY_TARGETS_INVALID")
        target = cast(dict[str, Any], raw)
        if (
            set(target) != {"role", "container_id", "image_id"}
            or not isinstance(target["role"], str)
            or target["role"] not in ROLES
            or not isinstance(target["container_id"], str)
            or re.fullmatch(r"[a-f0-9]{64}", target["container_id"]) is None
            or not isinstance(target["image_id"], str)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", target["image_id"]) is None
            or target["container_id"] in identities
        ):
            raise ValueError("ASC_INSTALL_INVENTORY_TARGETS_INVALID")
        identities.add(target["container_id"])
        roles.add(target["role"])
        validated.append(cast(dict[str, str], target))
    if roles != ROLES:
        raise ValueError("ASC_INSTALL_INVENTORY_INCOMPLETE")
    result: list[dict[str, Any]] = []
    for target in validated:
        record = docker.inspect("container", target["container_id"])
        if record is None:
            raise ValueError("ASC_INSTALL_INVENTORY_INSTANCE_MISSING")
        result.append(container(record, target, docker.project))
    # Detect a restart or replacement during the multi-container observation.
    for value, target in zip(result, validated, strict=True):
        current = docker.inspect("container", target["container_id"])
        if current is None or container(current, target, docker.project) != value:
            raise ValueError("ASC_INSTALL_INVENTORY_CHANGED_DURING_READ")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "source_project": docker.project,
        "containers": sorted(result, key=lambda r: (r["role"], r["container_id"])),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        request = load(args.request, 65536)
        docker = Docker(request["project"], request["installation_id"], args.daemon_id)
        value = collect(docker, request)
        raw = encode(value)
        if args.output.exists() and load(args.output) != value:
            raise ValueError("ASC_INSTALL_INVENTORY_PREVIOUS_SNAPSHOT_PRESERVED")
        if not args.output.exists():
            atomic(args.output, raw)
        sys.stdout.buffer.write(
            encode(
                {
                    "code": "ASC_INSTALL_INVENTORY_COMPLETE",
                    "containers": len(value["containers"]),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "runtime_changed": False,
                }
            )
            + b"\n"
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
