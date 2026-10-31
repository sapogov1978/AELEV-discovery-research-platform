"""Connect the two existing renewal operators, never read their private state."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_recovery import RecoveryOperator, publish, require
from asc_host_telemetry_issuers import MAPPING

PROVIDERS = {
    "sql": ("postgresql", "sql-client-renewal.py", "sql-renewal-status"),
    "telemetry": ("telemetry", "telemetry-renewal.py", "telemetry-renewal-status"),
}


def extract(
    client: RecoveryOperator, kind: str, image: str, helper_update: bool = False
) -> Path:
    """Read a pinned public artifact; no state or key is mounted into Docker."""
    prefix, filename, _ = PROVIDERS[kind]
    require(
        re.fullmatch(r"sha256:[a-f0-9]{64}", image) is not None,
        "ASC_INSTALL_CERTIFICATE_OPERATOR_IMAGE_INVALID",
    )
    info = cast(
        dict[str, Any],
        json.loads(client.command("image", "inspect", image, "--format", "{{json .}}")),
    )
    require(
        info.get("Id") == image
        and not info.get("Config", {}).get("Volumes")
        and info.get("Config", {})
        .get("Labels", {})
        .get("io.aelev." + prefix + ".certificate-delivery")
        == "1",
        "ASC_INSTALL_CERTIFICATE_OPERATOR_IMAGE_INVALID",
    )
    names = [filename, "vendor/aelev-renewal-delivery-1.0.0.zip"]
    if helper_update:
        require(
            info.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.renewal.helper-update")
            == "1",
            "ASC_INSTALL_CERTIFICATE_OPERATOR_IMAGE_INVALID",
        )
    code = (
        "import base64,json;from pathlib import Path; names="
        + repr(names)
        + ";print(json.dumps({n:base64.b64encode((Path('/opt/aelev')/n)"
        + ".read_bytes()).decode() for n in names}))"
    )
    raw = client.command(
        "run",
        "--rm",
        "--read-only",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--memory",
        "64m",
        "--pids-limit",
        "16",
        "--entrypoint",
        "python",
        image,
        "-S",
        "-c",
        code,
    )
    require(len(raw) <= 350000, "ASC_INSTALL_CERTIFICATE_OPERATOR_OUTPUT_INVALID")
    value = json.loads(raw)
    require(
        isinstance(value, dict) and set(value) == set(names),
        "ASC_INSTALL_CERTIFICATE_OPERATOR_OUTPUT_INVALID",
    )
    root = artifacts.owner_root(client.cache)
    selected = root / (
        "certificate-operator-" + kind + "-" + image.removeprefix("sha256:")
    )
    require(
        not selected.is_symlink(), "ASC_INSTALL_CERTIFICATE_OPERATOR_ARTIFACT_CHANGED"
    )
    selected.mkdir(mode=0o700, exist_ok=True)
    artifacts.check_private(selected, directory=True)
    vendor = selected / "vendor"
    require(
        not vendor.is_symlink(), "ASC_INSTALL_CERTIFICATE_OPERATOR_ARTIFACT_CHANGED"
    )
    vendor.mkdir(mode=0o700, exist_ok=True)
    artifacts.check_private(vendor, directory=True)
    for name in names:
        body = base64.b64decode(value[name], validate=True)
        require(
            0 < len(body) <= 131072, "ASC_INSTALL_CERTIFICATE_OPERATOR_OUTPUT_INVALID"
        )
        publish(selected / name, body)
    return selected / filename


def invocation(
    script: Path,
    state: Path,
    action: str,
    spec: Path | None = None,
    expected_helper: str | None = None,
) -> tuple[subprocess.CompletedProcess[bytes], str]:
    arguments = [sys.executable, "-S", str(script), action, "--state", str(state)]
    if spec is not None:
        arguments += ["--input", str(spec)]
    if expected_helper is not None:
        require(
            action == "bind-delivery"
            and spec is not None
            and re.fullmatch(r"sha256:[a-f0-9]{64}", expected_helper) is not None,
            "ASC_INSTALL_CERTIFICATE_TASK_REQUEST_INVALID",
        )
        arguments += ["--expected-helper", expected_helper]
    try:
        result = subprocess.run(
            arguments,
            env=artifacts.child_environment(),
            capture_output=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("ASC_INSTALL_CERTIFICATE_OPERATOR_UNCONFIRMED") from None
    code = "OPERATOR_RESPONSE_UNCONFIRMED"
    for line in (result.stdout + b"\n" + result.stderr).splitlines():
        if len(line) > 2048:
            continue
        try:
            parsed: Any = json.loads(line)
            if isinstance(parsed, dict):
                parsed = cast(dict[str, Any], parsed)
                candidate = parsed.get("code", parsed.get("message"))
                if isinstance(candidate, str) and re.fullmatch(
                    r"(?:PG_RENEWAL|TELEMETRY_RENEWAL)_[A-Z0-9_]{1,96}", candidate
                ):
                    code = candidate
        except (ValueError, TypeError):
            continue
    artifacts.save(
        script.parent / ("invocation-" + uuid.uuid4().hex + ".json"),
        {"action": action, "returncode": result.returncode, "code": code},
    )
    return result, code


def invoke(
    script: Path,
    state: Path,
    action: str,
    spec: Path | None = None,
    expected_helper: str | None = None,
) -> dict[str, Any]:
    """Only a proved busy lock is retryable; all other failures stop the stage."""
    deadline = time.monotonic() + 60
    while True:
        result, code = invocation(script, state, action, spec, expected_helper)
        if result.returncode == 0 or code not in {
            "PG_RENEWAL_BUSY",
            "TELEMETRY_RENEWAL_BUSY",
        }:
            break
        require(time.monotonic() < deadline, "ASC_INSTALL_CERTIFICATE_OPERATOR_BUSY")
        time.sleep(1)
    require(
        result.returncode == 0 and len(result.stdout) <= 65536,
        "ASC_INSTALL_CERTIFICATE_OPERATOR_UNCONFIRMED",
    )
    value: Any = json.loads(result.stdout)
    require(isinstance(value, dict), "ASC_INSTALL_CERTIFICATE_OPERATOR_UNCONFIRMED")
    return cast(dict[str, Any], value)


def configure(
    client: RecoveryOperator, installation: str, image: str, request: Path
) -> dict[str, Any]:
    """Before any runtime stop, bind/upgrade/verify exactly the previous tasks."""
    require(
        client.system == "Darwin", "ASC_INSTALL_CERTIFICATE_TIMER_PROFILE_UNSUPPORTED"
    )
    value = json.loads(artifacts.read_private(request, 65536))
    require(
        isinstance(value, dict)
        and set(value) - {"helper_image", "previous_helper_image"}
        == {"schema_version", "sql", "telemetry"}
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1,
        "ASC_INSTALL_CERTIFICATE_TASK_REQUEST_INVALID",
    )
    if "helper_image" in value:
        require(
            isinstance(value["helper_image"], str)
            and re.fullmatch(r"sha256:[a-f0-9]{64}", value["helper_image"]) is not None,
            "ASC_INSTALL_CERTIFICATE_OPERATOR_IMAGE_INVALID",
        )
        image = cast(str, value["helper_image"])
    previous_helper = value.get("previous_helper_image")
    require(
        previous_helper is None
        or "helper_image" in value
        and isinstance(previous_helper, str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", previous_helper) is not None,
        "ASC_INSTALL_CERTIFICATE_TASK_REQUEST_INVALID",
    )
    require(
        client.command("info", "--format", "{{.ID}}").decode().strip() == client.daemon,
        "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
    )
    helper = json.loads(
        client.command("image", "inspect", image, "--format", "{{json .}}")
    )
    require(
        helper.get("Id") == image
        and helper.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.certificate-delivery")
        == "1",
        "ASC_INSTALL_CERTIFICATE_OPERATOR_IMAGE_INVALID",
    )
    cache = artifacts.owner_root(client.cache)
    operations = []
    # Validate both input capabilities and scopes before changing either task.
    for kind in PROVIDERS:
        entry = value[kind]
        require(
            isinstance(entry, dict) and set(entry) == {"image", "state"},
            "ASC_INSTALL_CERTIFICATE_TASK_REQUEST_INVALID",
        )
        state = Path(entry["state"])
        artifacts.check_private(state, directory=True)
        script = extract(client, kind, entry["image"], previous_helper is not None)
        _, _, role = PROVIDERS[kind]
        labels = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": installation,
            "io.aelev.project": client.project,
            "io.aelev.role": role,
        }
        volume = client.project + "_" + role
        listed = (
            client.command("volume", "ls", "--format", "{{.Name}}")
            .decode()
            .splitlines()
        )
        if volume not in listed:
            args = ["volume", "create", "--driver", "local"]
            for key, item in sorted(labels.items()):
                args += ["--label", key + "=" + item]
            client.command(*args, volume)
        metadata = json.loads(
            client.command("volume", "inspect", volume, "--format", "{{json .}}")
        )
        require(
            metadata.get("Labels") == labels
            and metadata.get("Driver") == "local"
            and metadata.get("Scope") == "local"
            and metadata.get("Options") in (None, {}),
            "ASC_INSTALL_CERTIFICATE_VOLUME_SCOPE_INVALID",
        )
        client.command(
            "run",
            "--rm",
            "--read-only",
            "--network",
            "none",
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "CHOWN",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "128m",
            "--pids-limit",
            "16",
            "--mount",
            "type=volume,source="
            + volume
            + ",target=/var/lib/aelev-material,volume-nocopy",
            "--entrypoint",
            "python",
            image,
            "-m",
            "advance_screening.installation_material",
            "initialize",
            "--root",
            "/var/lib/aelev-material",
            "--role",
            role,
        )
        mapping = {"client": ("database", "client.crt")} if kind == "sql" else MAPPING
        spec = {
            "schema_version": 1,
            "consumer_owner": "advance-screening",
            "installation_id": installation,
            "project": client.project,
            "docker": str(Path(client.docker).resolve(strict=True)),
            "docker_endpoint": client.endpoint,
            "daemon_id": client.daemon,
            "image": image,
            "destinations": [
                {
                    "id": name,
                    "role": target,
                    "file": filename,
                    "volume": client.project + "_" + target,
                }
                for name, (target, filename) in sorted(mapping.items())
            ],
            "report": {"role": role, "file": "status.json", "volume": volume},
        }
        spec_path = cache / (
            "certificate-destination-"
            + kind
            + "-"
            + hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            + ".json"
        )
        publish(spec_path, json.dumps(spec, sort_keys=True).encode())
        operations.append((kind, script, state, spec_path))
    for _kind, script, state, spec_path in operations:
        if previous_helper is None:
            invoke(script, state, "bind-delivery", spec_path)
        else:
            invoke(
                script, state, "bind-delivery", spec_path, cast(str, previous_helper)
            )
    for _kind, script, state, _spec_path in operations:
        invoke(script, state, "upgrade-delivery")
        report = invoke(script, state, "once")
        require(
            report.get("healthy") is True, "ASC_INSTALL_CERTIFICATE_DELIVERY_NOT_READY"
        )
    return {
        "sql_certificate_delivery_verified": True,
        "telemetry_certificate_delivery_verified": True,
    }
