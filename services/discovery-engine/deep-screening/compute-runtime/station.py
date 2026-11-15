"""Portable owner-local lifecycle for one opaque Deep Screening provider."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

LOGGER = logging.getLogger("deep_screening.compute_station")
ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "compose.compute.yml"
NATIVE_COMPOSE = ROOT / "compose.compute.spire.yml"
PINNED_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
SERVICE = "deep-screening-model-module"
CONTRACT_LABEL = "opaque-provider-v1"


def object_value(value: object, code: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError(code)
    return cast(dict[str, Any], value)


def list_value(value: object, code: str) -> list[Any]:
    if not isinstance(value, list):
        raise RuntimeError(code)
    return cast(list[Any], value)


def _execute(arguments: list[str], *, capture: bool = False) -> str:
    result = subprocess.run(
        arguments,
        check=True,
        text=True,
        capture_output=capture,
    )
    return result.stdout.strip() if capture else ""


def _docker() -> str:
    selected = shutil.which("docker")
    if not selected or not Path(selected).is_absolute():
        raise RuntimeError("DSS_COMPUTE_LOCAL_DOCKER_REQUIRED")
    return selected


def _local_engine(docker: str) -> tuple[dict[str, Any], str]:
    context = _execute([docker, "context", "show"], capture=True)
    raw = list_value(
        json.loads(_execute([docker, "context", "inspect", context], capture=True)),
        "DSS_COMPUTE_LOCAL_DOCKER_REQUIRED",
    )
    if len(raw) != 1:
        raise RuntimeError("DSS_COMPUTE_LOCAL_DOCKER_REQUIRED")
    row = object_value(raw[0], "DSS_COMPUTE_LOCAL_DOCKER_REQUIRED")
    endpoint = row.get("Endpoints", {}).get("docker", {}).get("Host")
    system = platform.system()
    local = isinstance(endpoint, str) and (
        (system == "Windows" and endpoint.startswith("npipe:////./pipe/"))
        or (
            system != "Windows"
            and re.fullmatch(r"unix:///[^,\r\n\x00]+", endpoint) is not None
        )
    )
    if not local:
        raise RuntimeError("DSS_COMPUTE_REMOTE_DOCKER_FORBIDDEN")
    info = object_value(
        json.loads(
            _execute(
                [
                    docker,
                    "--host",
                    cast(str, endpoint),
                    "info",
                    "--format",
                    "{{json .}}",
                ],
                capture=True,
            )
        ),
        "DSS_COMPUTE_LOCAL_DOCKER_REQUIRED",
    )
    if info.get("OSType") != "linux":
        raise RuntimeError("DSS_COMPUTE_LINUX_CONTAINERS_REQUIRED")
    return info, cast(str, endpoint)


def _validate_env_file(env_file: Path) -> None:
    if (
        not env_file.is_file()
        or env_file.is_symlink()
        or env_file.stat().st_size > 1024 * 1024
    ):
        raise RuntimeError("DSS_COMPUTE_ENV_FILE_INVALID")


def _compose(
    docker: str, endpoint: str, env_file: Path, native_svid_volume: bool = False
) -> list[str]:
    _validate_env_file(env_file)
    result = [
        docker,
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


def _configuration(
    command: list[str], native_svid_volume: bool = False
) -> dict[str, Any]:
    raw = object_value(
        json.loads(_execute(command + ["config", "--format", "json"], capture=True)),
        "DSS_COMPUTE_CONFIGURATION_INVALID",
    )
    services = object_value(raw.get("services"), "DSS_COMPUTE_CONFIGURATION_INVALID")
    if set(services) != {SERVICE}:
        raise RuntimeError("DSS_COMPUTE_CONFIGURATION_INVALID")
    service = object_value(services[SERVICE], "DSS_COMPUTE_CONFIGURATION_INVALID")
    if not PINNED_IMAGE.fullmatch(str(service.get("image", ""))):
        raise RuntimeError("DSS_COMPUTE_PINNED_IMAGE_REQUIRED")
    if any(
        service.get(key) not in (None, [], {})
        for key in ("command", "entrypoint", "environment")
    ):
        raise RuntimeError("DSS_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    labels = object_value(service.get("labels"), "DSS_COMPUTE_CONFIGURATION_INVALID")
    if (
        labels.get("io.aelev.owner") != "deep-screening"
        or labels.get("io.aelev.deep-screening.compute-contract") != CONTRACT_LABEL
    ):
        raise RuntimeError("DSS_COMPUTE_CONTRACT_LABEL_INVALID")
    volumes = [
        object_value(item, "DSS_COMPUTE_CONFIGURATION_INVALID")
        for item in list_value(
            service.get("volumes"), "DSS_COMPUTE_CONFIGURATION_INVALID"
        )
    ]
    networks = object_value(
        service.get("networks"), "DSS_COMPUTE_CONFIGURATION_INVALID"
    )
    if not any(
        item.get("target") == "/run/secrets/provider/credential.env"
        and item.get("read_only") is True
        for item in volumes
    ) or set(networks) != {"provider-egress"}:
        raise RuntimeError("DSS_COMPUTE_PROVIDER_RUNTIME_INVALID")
    if native_svid_volume:
        _native_configuration(raw, service, "/run/secrets/model-module")
    return raw


def _native_configuration(
    model: dict[str, Any], service: dict[str, Any], target: str
) -> None:
    mounts = [
        object_value(item, "DSS_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID")
        for item in list_value(
            service["volumes"], "DSS_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID"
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
        raise RuntimeError("DSS_COMPUTE_NATIVE_IDENTITY_MOUNTS_INVALID")


def _native_inputs(executable: str, endpoint: str, model: dict[str, Any]) -> None:
    service = model["services"][SERVICE]
    policy = next(
        item for item in service["volumes"] if item["target"].endswith("/identity.json")
    )
    path = Path(policy["source"])
    if not path.is_file() or any(p.is_symlink() for p in (path, *path.parents)):
        raise RuntimeError("DSS_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    with path.open("rb") as stream:
        raw = stream.read(16385)
    if not 0 < len(raw) <= 16384:
        raise RuntimeError("DSS_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    value = object_value(json.loads(raw), "DSS_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    if value.get("delivery") != "spire-file-v1":
        raise RuntimeError("DSS_COMPUTE_NATIVE_IDENTITY_POLICY_INVALID")
    name = model["volumes"]["compute-provider-svid"]["name"]
    rows = [
        object_value(item, "DSS_COMPUTE_NATIVE_SVID_VOLUME_INVALID")
        for item in list_value(
            json.loads(
                _execute(
                    [executable, "--host", endpoint, "volume", "inspect", name],
                    capture=True,
                )
            ),
            "DSS_COMPUTE_NATIVE_SVID_VOLUME_INVALID",
        )
    ]
    if len(rows) != 1:
        raise RuntimeError("DSS_COMPUTE_NATIVE_SVID_VOLUME_INVALID")
    labels = object_value(
        rows[0].get("Labels") or {}, "DSS_COMPUTE_NATIVE_SVID_VOLUME_INVALID"
    )
    if (
        labels.get("io.aelev.owner") != "infrastructure-spire"
        or labels.get("io.aelev.role") != "svid"
    ):
        raise RuntimeError("DSS_COMPUTE_NATIVE_SVID_VOLUME_INVALID")


def _directory_inputs(model: dict[str, Any]) -> None:
    mounts = [
        object_value(item, "DSS_COMPUTE_TLS_DIRECTORY_REQUIRED")
        for item in list_value(
            model["services"][SERVICE]["volumes"], "DSS_COMPUTE_TLS_DIRECTORY_REQUIRED"
        )
    ]
    root = next(
        (item for item in mounts if item.get("target") == "/run/secrets/model-module"),
        dict[str, Any](),
    )
    path = Path(root.get("source", ""))
    if root.get("type") != "bind" or not path.is_dir() or path.is_symlink():
        raise RuntimeError("DSS_COMPUTE_TLS_DIRECTORY_REQUIRED")


def run(
    action: str, env_file: Path, timeout: int, native_svid_volume: bool = False
) -> None:
    docker = _docker()
    info, endpoint = _local_engine(docker)
    command = _compose(docker, endpoint, env_file, native_svid_volume)
    _execute(command + ["version"], capture=True)
    configuration = _configuration(command, native_svid_volume)
    if native_svid_volume and action in {"doctor", "prepare", "start"}:
        _native_inputs(docker, endpoint, configuration)
    elif action in {"doctor", "prepare", "start"}:
        _directory_inputs(configuration)
    if action == "prepare":
        _execute(command + ["pull"])
    elif action == "start":
        _execute(command + ["up", "--detach", "--wait", "--wait-timeout", str(timeout)])
    elif action == "status":
        _execute(command + ["ps"])
    elif action == "stop":
        _execute(command + ["stop", "--timeout", str(timeout)])
    elif action != "doctor":
        raise RuntimeError("DSS_COMPUTE_ACTION_INVALID")
    LOGGER.info(
        json.dumps(
            {
                "event": "deep_screening_compute_station",
                "action": action,
                "architecture": info.get("Architecture"),
                "compute_contract": CONTRACT_LABEL,
                "services": sorted(configuration["services"]),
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
    args = parser.parse_args()
    if not 1 <= args.timeout <= 1800:
        raise SystemExit("DSS_COMPUTE_TIMEOUT_INVALID")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run(args.action, args.env_file, args.timeout, args.native_svid_volume)
    except (
        json.JSONDecodeError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        LOGGER.error(
            json.dumps(
                {
                    "event": "deep_screening_compute_station_failed",
                    "code": str(error),
                    "action": args.action,
                },
                sort_keys=True,
            )
        )
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
