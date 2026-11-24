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
PINNED_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
LOCAL_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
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


def _compose(docker: str, endpoint: str, env_file: Path) -> list[str]:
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
    declared = [
        line.partition("=")[2].strip().strip("\"'")
        for line in env_file.read_text().splitlines()
        if line.startswith("AELEV_DSS_MODEL_MODULE_TLS_VOLUME=")
    ]
    if len(declared) > 1:
        raise RuntimeError("DSS_COMPUTE_TLS_VOLUME_INVALID")
    if declared and declared[0]:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", declared[0]) is None:
            raise RuntimeError("DSS_COMPUTE_TLS_VOLUME_INVALID")
        result.extend(("-f", str(COMPOSE.with_name("compose.compute.volume.yml"))))
    return result


def _configuration(
    command: list[str], *, allow_local_image_ids: bool = False
) -> dict[str, Any]:
    raw = object_value(
        json.loads(_execute(command + ["config", "--format", "json"], capture=True)),
        "DSS_COMPUTE_CONFIGURATION_INVALID",
    )
    services = object_value(raw.get("services"), "DSS_COMPUTE_CONFIGURATION_INVALID")
    if set(services) != {SERVICE}:
        raise RuntimeError("DSS_COMPUTE_CONFIGURATION_INVALID")
    service = object_value(services[SERVICE], "DSS_COMPUTE_CONFIGURATION_INVALID")
    image = str(service.get("image", ""))
    if not PINNED_IMAGE.fullmatch(image) and not (
        allow_local_image_ids and LOCAL_IMAGE_ID.fullmatch(image)
    ):
        raise RuntimeError("DSS_COMPUTE_PINNED_IMAGE_REQUIRED")
    if any(service.get(key) not in (None, [], {}) for key in ("command", "entrypoint")):
        raise RuntimeError("DSS_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    environment = object_value(
        service.get("environment"), "DSS_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN"
    )
    if set(environment) != {"AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG"}:
        raise RuntimeError("DSS_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    declared = environment["AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG"]
    if (
        not isinstance(declared, str)
        or not Path(declared).is_absolute()
        or ".." in Path(declared).parts
        or not Path(declared).is_relative_to("/run/secrets/model-module")
        or Path(declared) == Path("/run/secrets/model-module")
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
    return raw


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
    if root.get("type") == "volume" and root.get("read_only") is True:
        volumes = object_value(model.get("volumes"), "DSS_COMPUTE_TLS_VOLUME_INVALID")
        declaration = object_value(
            volumes.get(str(root.get("source"))), "DSS_COMPUTE_TLS_VOLUME_INVALID"
        )
        if declaration.get("external") is True and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]*", str(declaration.get("name", ""))
        ):
            return
        raise RuntimeError("DSS_COMPUTE_TLS_VOLUME_INVALID")
    if root.get("type") != "bind" or not path.is_dir() or path.is_symlink():
        raise RuntimeError("DSS_COMPUTE_TLS_DIRECTORY_REQUIRED")


def local_image(docker: str, endpoint: str, image: str, architecture: str) -> None:
    rows = list_value(
        json.loads(
            _execute(
                [docker, "--host", endpoint, "image", "inspect", image], capture=True
            )
        ),
        "DSS_COMPUTE_LOCAL_IMAGE_INVALID",
    )
    if len(rows) != 1:
        raise RuntimeError("DSS_COMPUTE_LOCAL_IMAGE_INVALID")
    row = object_value(rows[0], "DSS_COMPUTE_LOCAL_IMAGE_INVALID")
    config = object_value(row.get("Config"), "DSS_COMPUTE_LOCAL_IMAGE_INVALID")
    labels = object_value(config.get("Labels"), "DSS_COMPUTE_LOCAL_IMAGE_INVALID")
    expected_arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(
        architecture, architecture
    )
    if (
        row.get("Id") != image
        or row.get("Os") != "linux"
        or row.get("Architecture") != expected_arch
        or labels.get("io.aelev.owner") != "deep-screening"
        or labels.get("io.aelev.deep-screening.compute-contract")
        != "opaque-provider-v1"
    ):
        raise RuntimeError("DSS_COMPUTE_LOCAL_IMAGE_INVALID")


def run(
    action: str, env_file: Path, timeout: int, *, allow_local_image_ids: bool = False
) -> None:
    docker = _docker()
    info, endpoint = _local_engine(docker)
    command = _compose(docker, endpoint, env_file)
    _execute(command + ["version"], capture=True)
    configuration = _configuration(command, allow_local_image_ids=allow_local_image_ids)
    image = str(configuration["services"][SERVICE]["image"])
    is_local = LOCAL_IMAGE_ID.fullmatch(image) is not None
    if action in {"doctor", "prepare", "start"}:
        _directory_inputs(configuration)
        if is_local:
            local_image(docker, endpoint, image, str(info.get("Architecture", "")))
    if action == "prepare" and not is_local:
        _execute(command + ["pull"])
    elif action == "prepare":
        pass  # Existing exact local image verified above; never pull an alias.
    elif action == "start":
        _execute(
            command
            + [
                "up",
                *(["--pull", "never"] if is_local else []),
                "--detach",
                "--wait",
                "--wait-timeout",
                str(timeout),
            ]
        )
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
                "image_reference": image,
                "image_reference_kind": "LOCAL_DOCKER_IMAGE_ID"
                if is_local
                else "REGISTRY_MANIFEST_DIGEST",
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
    parser.add_argument("--allow-local-image-ids", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 1800:
        raise SystemExit("DSS_COMPUTE_TIMEOUT_INVALID")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run(
            args.action,
            args.env_file,
            args.timeout,
            allow_local_image_ids=args.allow_local_image_ids,
        )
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
