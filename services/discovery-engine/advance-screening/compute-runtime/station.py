"""Portable lifecycle for one opaque Advance Screening compute provider."""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deployment" / "compose.compute.yml"
NATIVE_COMPOSE = ROOT / "deployment" / "compose.compute.spire.yml"
SERVICE = "advance-screening-compute-provider"
PINNED_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")


def object_value(value: object, code: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError(code)
    return cast(dict[str, Any], value)


def list_value(value: object, code: str) -> list[Any]:
    if not isinstance(value, list):
        raise RuntimeError(code)
    return cast(list[Any], value)


def execute(arguments: list[str], *, capture: bool = False) -> str:
    result = subprocess.run(arguments, check=True, text=True, capture_output=capture)
    return result.stdout.strip() if capture else ""


def docker() -> str:
    value = shutil.which("docker")
    if not value or not Path(value).is_absolute():
        raise RuntimeError("ASC_COMPUTE_LOCAL_DOCKER_REQUIRED")
    return value


def local_engine(executable: str) -> tuple[dict[str, Any], str]:
    context = execute([executable, "context", "show"], capture=True)
    raw = list_value(
        json.loads(execute([executable, "context", "inspect", context], capture=True)),
        "ASC_COMPUTE_LOCAL_DOCKER_REQUIRED",
    )
    if len(raw) != 1:
        raise RuntimeError("ASC_COMPUTE_LOCAL_DOCKER_REQUIRED")
    row = object_value(raw[0], "ASC_COMPUTE_LOCAL_DOCKER_REQUIRED")
    endpoint = row.get("Endpoints", {}).get("docker", {}).get("Host")
    local = isinstance(endpoint, str) and (
        (platform.system() == "Windows" and endpoint.startswith("npipe:////./pipe/"))
        or (
            platform.system() != "Windows"
            and re.fullmatch(r"unix:///[^,\r\n\x00]+", endpoint) is not None
        )
    )
    if not local:
        raise RuntimeError("ASC_COMPUTE_REMOTE_DOCKER_FORBIDDEN")
    info = object_value(
        json.loads(
            execute(
                [
                    executable,
                    "--host",
                    cast(str, endpoint),
                    "info",
                    "--format",
                    "{{json .}}",
                ],
                capture=True,
            )
        ),
        "ASC_COMPUTE_LOCAL_DOCKER_REQUIRED",
    )
    if info.get("OSType") != "linux":
        raise RuntimeError("ASC_COMPUTE_LINUX_CONTAINERS_REQUIRED")
    return info, cast(str, endpoint)


def command(
    executable: str, endpoint: str, env_file: Path, native_svid_volume: bool = False
) -> list[str]:
    if (
        not env_file.is_file()
        or env_file.is_symlink()
        or env_file.stat().st_size > 1024 * 1024
    ):
        raise RuntimeError("ASC_COMPUTE_ENV_FILE_INVALID")
    result = [
        executable,
        "--host",
        endpoint,
        "compose",
        "--env-file",
        str(env_file.resolve()),
        "-f",
        str(COMPOSE),
    ]
    if native_svid_volume:
        result += ["-f", str(NATIVE_COMPOSE)]
    return result


def configuration(
    compose: list[str], native_svid_volume: bool = False
) -> dict[str, Any]:
    raw = object_value(
        json.loads(execute(compose + ["config", "--format", "json"], capture=True)),
        "ASC_COMPUTE_CONFIGURATION_INVALID",
    )
    services = object_value(raw.get("services"), "ASC_COMPUTE_CONFIGURATION_INVALID")
    if set(services) != {SERVICE}:
        raise RuntimeError("ASC_COMPUTE_CONFIGURATION_INVALID")
    service = object_value(services[SERVICE], "ASC_COMPUTE_CONFIGURATION_INVALID")
    if not PINNED_IMAGE.fullmatch(str(service.get("image", ""))):
        raise RuntimeError("ASC_COMPUTE_PINNED_IMAGE_REQUIRED")
    if any(
        service.get(field) not in (None, [], {})
        for field in ("environment", "command", "entrypoint")
    ):
        raise RuntimeError("ASC_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    labels = object_value(service.get("labels"), "ASC_COMPUTE_CONFIGURATION_INVALID")
    if (
        labels.get("io.aelev.owner") != "advance-screening"
        or labels.get("io.aelev.advance-screening.compute-contract")
        != "opaque-provider-v1"
    ):
        raise RuntimeError("ASC_COMPUTE_CONTRACT_LABEL_INVALID")
    volumes = [
        object_value(item, "ASC_COMPUTE_CONFIGURATION_INVALID")
        for item in list_value(
            service.get("volumes"), "ASC_COMPUTE_CONFIGURATION_INVALID"
        )
    ]
    networks = object_value(
        service.get("networks"), "ASC_COMPUTE_CONFIGURATION_INVALID"
    )
    if not any(
        item.get("target") == "/run/secrets/provider/credential.env"
        and item.get("read_only") is True
        for item in volumes
    ) or set(networks) != {"provider-egress"}:
        raise RuntimeError("ASC_COMPUTE_PROVIDER_RUNTIME_INVALID")
    if native_svid_volume:
        native_configuration(raw, service, "/run/secrets/compute-provider")
    return raw


def native_configuration(
    model: dict[str, Any], service: dict[str, Any], target: str
) -> None:
    mounts = [
        object_value(item, "ASC_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID")
        for item in list_value(
            service["volumes"], "ASC_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID"
        )
    ]
    mapped = {item.get("target"): item for item in mounts}
    root = mapped.get(target, {})
    policy = mapped.get(target + "/identity.json", {})
    secret = mapped.get("/run/secrets/provider/credential.env", {})
    volume = model.get("volumes", {}).get("compute-provider-svid", {})
    if (
        len(mounts) != 3
        or set(mapped)
        != {target, target + "/identity.json", "/run/secrets/provider/credential.env"}
        or any(item.get("read_only") is not True for item in mapped.values())
        or root.get("type") != "volume"
        or root.get("source") != "compute-provider-svid"
        or root.get("volume", {}).get("nocopy") is not True
        or root.get("bind")
        or volume.get("external") is not True
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", str(volume.get("name", ""))
        )
        or any(
            item.get("type") != "bind"
            or item.get("bind", {}).get("create_host_path") is not False
            or not item.get("source")
            for item in (policy, secret)
        )
    ):
        raise RuntimeError("ASC_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID")


def native_inputs(executable: str, endpoint: str, model: dict[str, Any]) -> None:
    service = model["services"][SERVICE]
    policy = next(
        item for item in service["volumes"] if item["target"].endswith("/identity.json")
    )
    path = Path(policy["source"])
    if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
        raise RuntimeError("ASC_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    with path.open("rb") as stream:
        raw = stream.read(16385)
    if not 0 < len(raw) <= 16384:
        raise RuntimeError("ASC_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    value = object_value(json.loads(raw), "ASC_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    if value.get("delivery") != "spire-file-v1":
        raise RuntimeError("ASC_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    name = model["volumes"]["compute-provider-svid"]["name"]
    rows = [
        object_value(item, "ASC_COMPUTE_NATIVE_SVID_VOLUME_INVALID")
        for item in list_value(
            json.loads(
                execute(
                    [executable, "--host", endpoint, "volume", "inspect", name],
                    capture=True,
                )
            ),
            "ASC_COMPUTE_NATIVE_SVID_VOLUME_INVALID",
        )
    ]
    if len(rows) != 1:
        raise RuntimeError("ASC_COMPUTE_NATIVE_SVID_VOLUME_INVALID")
    labels = object_value(
        rows[0].get("Labels") or {}, "ASC_COMPUTE_NATIVE_SVID_VOLUME_INVALID"
    )
    if (
        labels.get("io.aelev.owner") != "infrastructure-spire"
        or labels.get("io.aelev.role") != "svid"
    ):
        raise RuntimeError("ASC_COMPUTE_NATIVE_SVID_VOLUME_INVALID")


def directory_inputs(model: dict[str, Any]) -> None:
    mounts = [
        object_value(item, "ASC_COMPUTE_TLS_DIRECTORY_REQUIRED")
        for item in list_value(
            model["services"][SERVICE]["volumes"], "ASC_COMPUTE_TLS_DIRECTORY_REQUIRED"
        )
    ]
    root = next(
        (
            item
            for item in mounts
            if item.get("target") == "/run/secrets/compute-provider"
        ),
        dict[str, Any](),
    )
    path = Path(root.get("source", ""))
    if root.get("type") != "bind" or not path.is_dir() or path.is_symlink():
        raise RuntimeError("ASC_COMPUTE_TLS_DIRECTORY_REQUIRED")


def run(
    action: str, env_file: Path, timeout: int, native_svid_volume: bool = False
) -> None:
    executable = docker()
    info, endpoint = local_engine(executable)
    compose = command(executable, endpoint, env_file, native_svid_volume)
    execute(compose + ["version"], capture=True)
    value = configuration(compose, native_svid_volume)
    if native_svid_volume and action in {"doctor", "prepare", "start"}:
        native_inputs(executable, endpoint, value)
    elif action in {"doctor", "prepare", "start"}:
        directory_inputs(value)
    if action == "prepare":
        execute(compose + ["pull"])
    elif action == "start":
        execute(compose + ["up", "--detach", "--wait", "--wait-timeout", str(timeout)])
    elif action == "status":
        execute(compose + ["ps"])
    elif action == "stop":
        execute(compose + ["stop", "--timeout", str(timeout)])
    elif action != "doctor":
        raise RuntimeError("ASC_COMPUTE_ACTION_INVALID")
    print(
        json.dumps(
            {
                "event": "advance_screening_compute_station",
                "action": action,
                "architecture": info.get("Architecture"),
                "services": sorted(value["services"]),
                "started": action == "start",
                "native_svid_volume": native_svid_volume,
            },
            sort_keys=True,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("doctor", "prepare", "start", "status", "stop")
    )
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--native-svid-volume", action="store_true")
    arguments = parser.parse_args()
    if not 1 <= arguments.timeout <= 1800:
        raise SystemExit("ASC_COMPUTE_TIMEOUT_INVALID")
    try:
        run(
            arguments.action,
            arguments.env_file,
            arguments.timeout,
            arguments.native_svid_volume,
        )
    except (
        json.JSONDecodeError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        print(
            json.dumps(
                {
                    "event": "advance_screening_compute_station_failed",
                    "code": str(error),
                }
            )
        )
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
