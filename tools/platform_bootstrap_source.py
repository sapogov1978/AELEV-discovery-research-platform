"""Read an authorized SPIRE derivative export through existing owner procedures."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any
import uuid

import platform_bootstrap as package


def require(value: bool) -> None:
    if not value:
        raise ValueError("PLATFORM_BOOTSTRAP_SOURCE_UNVERIFIED")


def docker(arguments: list[str], environment: dict[str, str]) -> bytes:
    result = subprocess.run(
        ["docker", *arguments],
        env={
            **{
                key: os.environ[key]
                for key in ("PATH", "HOME", "TMPDIR")
                if key in os.environ
            },
            **{
                key: value
                for key, value in environment.items()
                if key in {"DOCKER_HOST", "DOCKER_CONFIG"}
            },
        },
        capture_output=True,
        timeout=90,
        check=False,
    )
    require(result.returncode == 0 and len(result.stdout) <= 360000)
    return result.stdout


def export(request: dict[str, Any], execution: Any) -> dict[str, Any]:
    # Observation IDs are deliberately fresh. A durable successful export receipt
    # cannot substitute for a current registration check, including on retries.
    request = {**request, "operation": str(uuid.uuid4())}
    require(
        request["procedure"] == "spire-install"
        and request["arguments"][0] == "export-bootstrap"
    )
    result = execution.target(request, "execute")
    require(result.get("status") == "COMMAND_SUCCEEDED")
    path = execution.absolute(
        str(Path(request["state_root"]) / request["operation"] / "stdout")
    )
    execution.private(path)
    require(path.stat().st_size <= 65536 and path.stat().st_nlink == 1)
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == result["stdout_sha256"])
    return package.object_value(json.loads(raw))


def metadata(value: dict[str, Any], request: dict[str, Any], project: str) -> None:
    expected = {
        "owner": "infrastructure-spire",
        "schema_version": 1,
        "operation_id": request["operation_id"],
        "node_id": request["node_id"],
        "resource_owner": request["resource_owner"],
        "request_digest": hashlib.sha256(
            json.dumps(request, sort_keys=True).encode()
        ).hexdigest(),
        "phase": "EXPORTED",
        "export_volume": project + "_bootstrap-export-" + request["operation_id"],
        "export_directory": "package",
    }
    require(
        set(value) == {*expected, "expires_at"}
        and all(value.get(key) == item for key, item in expected.items())
    )
    require(
        type(value["schema_version"]) is int
        and type(value["expires_at"]) in (float, int)
        and time.time() < value["expires_at"]
    )


def collect(value: dict[str, Any], execution: Any) -> dict[str, Any]:
    request, registration = value["execution"], value["registration"]
    arguments = request["arguments"]
    project, image = arguments[1:3]
    require(len(arguments) == 4)
    # The exact approved request is independently hash-pinned by node execution.
    input_root = Path(
        request["environment"]["AELEV_INFRASTRUCTURE_SPIRE_INITIAL_INPUT"]
    )
    require(
        request["inputs"]
        == {
            str(input_root / "request.json"): hashlib.sha256(
                json.dumps(registration, sort_keys=True, separators=(",", ":")).encode()
                + b"\n"
            ).hexdigest()
        }
    )
    before = export(request, execution)
    metadata(before, registration, project)
    volume = before["export_volume"]
    info = json.loads(docker(["volume", "inspect", volume], request["environment"]))
    labels = info[0].get("Labels") or {}
    require(
        len(info) == 1
        and info[0]["Name"] == volume
        and info[0]["Driver"] == "local"
        and not info[0].get("Options")
    )
    require(
        all(
            labels.get(key) == item
            for key, item in {
                "io.aelev.owner": "infrastructure-spire",
                "io.aelev.installation": project,
                "io.aelev.role": "bootstrap-export-" + registration["operation_id"],
            }.items()
        )
    )
    # Reuse the historical four-file reader, mounted only on the public derivative
    # volume. Docker logs must not retain the join token emitted on this pipe.
    reader = (
        "import base64,json,stat\nfrom pathlib import Path\nNAMES="
        + repr(package.NAMES)
        + "\n"
        + inspect.getsource(package.read)
        + "\nprint(json.dumps(read(Path('/run/bootstrap-export/package'))))"
    )
    raw = docker(
        [
            "run",
            "--rm",
            "--pull",
            "never",
            "--user",
            "10001:10001",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "128m",
            "--pids-limit",
            "16",
            "--log-driver",
            "none",
            "--mount",
            "type=volume,source=" + volume + ",target=/run/bootstrap-export,readonly",
            "--entrypoint",
            "python",
            image,
            "-S",
            "-c",
            reader,
        ],
        request["environment"],
    )
    encoded = package.object_value(json.loads(raw))
    files = package.decode(encoded, registration)
    require(json.loads(files["receipt.json"])["expires_at"] == before["expires_at"])
    after = export(request, execution)
    metadata(after, registration, project)
    require(after == before)
    return encoded


def agent_status(value: dict[str, Any]) -> dict[str, Any]:
    project = value["project"]
    environment = value["environment"]
    identifiers = (
        docker(
            [
                "ps",
                "--all",
                "--filter",
                "label=com.docker.compose.project=" + project,
                "--filter",
                "label=com.docker.compose.service=spire-agent",
                "--format",
                "{{.ID}}",
            ],
            environment,
        )
        .decode()
        .split()
    )
    require(len(identifiers) == 1)
    info = json.loads(docker(["inspect", identifiers[0]], environment))[0]
    labels = info["Config"].get("Labels") or {}
    require(
        labels.get("io.aelev.owner") == "infrastructure-spire"
        and labels.get("io.aelev.installation") == project
    )
    expected_image = json.loads(
        docker(["image", "inspect", value["image"]], environment)
    )[0]["Id"]
    require(info["Image"] == expected_image and info["State"]["Running"] is True)
    health = info["State"].get("Health", {}).get("Status")
    require(health in {"healthy", "starting"})
    return {
        "status": "SPIRE_AGENT_RUNNING",
        "container_id": info["Id"],
        "health": health,
        "image_id": info["Image"],
    }


def target(value: dict[str, Any], execution: Any) -> dict[str, Any]:
    if value["action"] == "collect":
        return collect(value, execution)
    require(value["action"] == "agent-status")
    return agent_status(value)
