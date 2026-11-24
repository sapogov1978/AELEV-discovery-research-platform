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
SERVICE = "advance-screening-compute-provider"
PINNED_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
LOCAL_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")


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


def command(executable: str, endpoint: str, env_file: Path) -> list[str]:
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
    declared = [
        line.partition("=")[2].strip().strip("\"'")
        for line in env_file.read_text().splitlines()
        if line.startswith("AELEV_ASC_COMPUTE_TLS_VOLUME=")
    ]
    if len(declared) > 1:
        raise RuntimeError("ASC_COMPUTE_TLS_VOLUME_INVALID")
    if declared and declared[0]:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", declared[0]) is None:
            raise RuntimeError("ASC_COMPUTE_TLS_VOLUME_INVALID")
        result.extend(("-f", str(COMPOSE.with_name("compose.compute.volume.yml"))))
    return result


def configuration(
    compose: list[str], *, allow_local_image_ids: bool = False
) -> dict[str, Any]:
    raw = object_value(
        json.loads(execute(compose + ["config", "--format", "json"], capture=True)),
        "ASC_COMPUTE_CONFIGURATION_INVALID",
    )
    services = object_value(raw.get("services"), "ASC_COMPUTE_CONFIGURATION_INVALID")
    if set(services) != {SERVICE}:
        raise RuntimeError("ASC_COMPUTE_CONFIGURATION_INVALID")
    service = object_value(services[SERVICE], "ASC_COMPUTE_CONFIGURATION_INVALID")
    image = str(service.get("image", ""))
    if not PINNED_IMAGE.fullmatch(image) and not (
        allow_local_image_ids and LOCAL_IMAGE_ID.fullmatch(image)
    ):
        raise RuntimeError("ASC_COMPUTE_PINNED_IMAGE_REQUIRED")
    if any(
        service.get(field) not in (None, [], {}) for field in ("command", "entrypoint")
    ):
        raise RuntimeError("ASC_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    environment = object_value(
        service.get("environment"), "ASC_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN"
    )
    if set(environment) != {"AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG"}:
        raise RuntimeError("ASC_COMPUTE_PROVIDER_OVERRIDE_FORBIDDEN")
    declared = environment["AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG"]
    if (
        not isinstance(declared, str)
        or not Path(declared).is_absolute()
        or ".." in Path(declared).parts
        or not Path(declared).is_relative_to("/run/secrets/compute-provider")
        or Path(declared) == Path("/run/secrets/compute-provider")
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
    return raw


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
    if root.get("type") == "volume" and root.get("read_only") is True:
        volumes = object_value(model.get("volumes"), "ASC_COMPUTE_TLS_VOLUME_INVALID")
        declaration = object_value(
            volumes.get(str(root.get("source"))), "ASC_COMPUTE_TLS_VOLUME_INVALID"
        )
        if declaration.get("external") is True and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]*", str(declaration.get("name", ""))
        ):
            return
        raise RuntimeError("ASC_COMPUTE_TLS_VOLUME_INVALID")
    if root.get("type") != "bind" or not path.is_dir() or path.is_symlink():
        raise RuntimeError("ASC_COMPUTE_TLS_DIRECTORY_REQUIRED")


def local_image(executable: str, endpoint: str, image: str, architecture: str) -> None:
    rows = list_value(
        json.loads(
            execute(
                [executable, "--host", endpoint, "image", "inspect", image],
                capture=True,
            )
        ),
        "ASC_COMPUTE_LOCAL_IMAGE_INVALID",
    )
    if len(rows) != 1:
        raise RuntimeError("ASC_COMPUTE_LOCAL_IMAGE_INVALID")
    row = object_value(rows[0], "ASC_COMPUTE_LOCAL_IMAGE_INVALID")
    config = object_value(row.get("Config"), "ASC_COMPUTE_LOCAL_IMAGE_INVALID")
    labels = object_value(config.get("Labels"), "ASC_COMPUTE_LOCAL_IMAGE_INVALID")
    expected_arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(
        architecture, architecture
    )
    if (
        row.get("Id") != image
        or row.get("Os") != "linux"
        or row.get("Architecture") != expected_arch
        or labels.get("io.aelev.owner") != "advance-screening"
        or labels.get("io.aelev.advance-screening.compute-contract")
        != "opaque-provider-v1"
    ):
        raise RuntimeError("ASC_COMPUTE_LOCAL_IMAGE_INVALID")


def run(
    action: str, env_file: Path, timeout: int, *, allow_local_image_ids: bool = False
) -> None:
    executable = docker()
    info, endpoint = local_engine(executable)
    compose = command(executable, endpoint, env_file)
    execute(compose + ["version"], capture=True)
    value = configuration(compose, allow_local_image_ids=allow_local_image_ids)
    image = str(value["services"][SERVICE]["image"])
    is_local = LOCAL_IMAGE_ID.fullmatch(image) is not None
    if action in {"doctor", "prepare", "start"}:
        directory_inputs(value)
        if is_local:
            local_image(executable, endpoint, image, str(info.get("Architecture", "")))
    if action == "prepare" and not is_local:
        execute(compose + ["pull"])
    elif action == "prepare":
        pass  # Existing exact local image verified above; never pull an alias.
    elif action == "start":
        execute(
            compose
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
    arguments = parser.parse_args()
    if not 1 <= arguments.timeout <= 1800:
        raise SystemExit("ASC_COMPUTE_TIMEOUT_INVALID")
    try:
        run(
            arguments.action,
            arguments.env_file,
            arguments.timeout,
            allow_local_image_ids=arguments.allow_local_image_ids,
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
