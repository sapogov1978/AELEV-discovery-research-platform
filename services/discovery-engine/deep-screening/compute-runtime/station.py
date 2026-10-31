"""Portable owner-local lifecycle for one Deep Screening compute station."""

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
from urllib.parse import urlsplit

LOGGER = logging.getLogger("deep_screening.compute_station")
ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "compose.compute.yml"
REMOTE_COMPOSE = ROOT / "compose.compute.remote-pilot.yml"
PINNED_IMAGE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
COMPUTE_MODES = frozenset({"LOCAL_RELEASE", "REMOTE_PILOT"})
REMOTE_CONFIGURATION = {
    "AELEV_DSS_REMOTE_PROVIDER": "ALIBABA_MODEL_STUDIO",
    "AELEV_DSS_REMOTE_PROVIDER_MODEL_ID": "qwen3.8-max-0902",
    "AELEV_DSS_REMOTE_PROVIDER_REASONING_EFFORT": "xhigh",
    "AELEV_DSS_REMOTE_PROVIDER_API_KEY_FILE": "/run/secrets/remote-provider/api-key",
    "AELEV_DSS_REMOTE_PROVIDER_MAX_CONCURRENCY": "1",
    "AELEV_DSS_REMOTE_PROVIDER_TIMEOUT_SECONDS": "120",
    "AELEV_DSS_REMOTE_PROVIDER_PROBE_TIMEOUT_SECONDS": "5",
    "AELEV_DSS_REMOTE_PROVIDER_PROBE_INTERVAL_SECONDS": "60",
    "AELEV_DSS_REMOTE_PROVIDER_MAX_OUTPUT_TOKENS": "32768",
}
REMOTE_WORKSPACE_HOST = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
    r"(?:cn-beijing|ap-southeast-1|ap-northeast-1|eu-central-1|"
    r"us-east-1|cn-hongkong)\.maas\.aliyuncs\.com$"
)
REMOTE_TRIAL_HOST = re.compile(
    r"^trial\.(?:cn-beijing|ap-southeast-1|cn-hongkong)\.maas\.aliyuncs\.com$"
)
REMOTE_LEGACY_HOSTS = frozenset(
    {
        "dashscope.aliyuncs.com",
        "dashscope-intl.aliyuncs.com",
        "dashscope-us.aliyuncs.com",
        "cn-hongkong.dashscope.aliyuncs.com",
    }
)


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
    raw = json.loads(_execute([docker, "context", "inspect", context], capture=True))
    if not isinstance(raw, list) or len(raw) != 1:
        raise RuntimeError("DSS_COMPUTE_LOCAL_DOCKER_REQUIRED")
    row = cast(dict[str, Any], raw[0])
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
    info = json.loads(
        _execute(
            [docker, "--host", cast(str, endpoint), "info", "--format", "{{json .}}"],
            capture=True,
        )
    )
    if not isinstance(info, dict) or info.get("OSType") != "linux":
        raise RuntimeError("DSS_COMPUTE_LINUX_CONTAINERS_REQUIRED")
    return cast(dict[str, Any], info), cast(str, endpoint)


def _compute_mode(env_file: Path) -> str:
    if (
        not env_file.is_file()
        or env_file.is_symlink()
        or env_file.stat().st_size > 1024 * 1024
    ):
        raise RuntimeError("DSS_COMPUTE_ENV_FILE_INVALID")
    modes: list[str] = []
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "AELEV_DSS_COMPUTE_MODE":
            modes.append(value.strip().strip("'\""))
    if len(modes) != 1 or modes[0] not in COMPUTE_MODES:
        raise RuntimeError("DSS_COMPUTE_MODE_INVALID")
    return modes[0]


def _compose(
    docker: str, endpoint: str, env_file: Path, compute_mode: str | None = None
) -> list[str]:
    mode = compute_mode or _compute_mode(env_file)
    command = [
        docker,
        "--host",
        endpoint,
        "compose",
        "--env-file",
        str(env_file.resolve()),
        "-f",
        str(COMPOSE),
    ]
    if mode == "REMOTE_PILOT":
        command.extend(["-f", str(REMOTE_COMPOSE)])
    return command


def _configuration(
    command: list[str], expected_mode: str | None = None
) -> dict[str, Any]:
    raw = json.loads(_execute(command + ["config", "--format", "json"], capture=True))
    if not isinstance(raw, dict):
        raise RuntimeError("DSS_COMPUTE_CONFIGURATION_INVALID")
    services = raw.get("services")
    if not isinstance(services, dict) or set(services) != {
        "deep-screening-model-module"
    }:
        raise RuntimeError("DSS_COMPUTE_CONFIGURATION_INVALID")
    for service in services.values():
        if not isinstance(service, dict) or not PINNED_IMAGE.fullmatch(
            str(service.get("image", ""))
        ):
            raise RuntimeError("DSS_COMPUTE_PINNED_IMAGE_REQUIRED")
        if expected_mode is not None:
            environment = service.get("environment")
            labels = service.get("labels")
            if (
                not isinstance(environment, dict)
                or not isinstance(labels, dict)
                or environment.get("AELEV_DSS_COMPUTE_MODE") != expected_mode
                or labels.get("io.aelev.deep-screening.compute-mode") != expected_mode
            ):
                raise RuntimeError("DSS_COMPUTE_MODE_ENVIRONMENT_OVERRIDE_FORBIDDEN")
            if expected_mode == "REMOTE_PILOT":
                for key, expected in REMOTE_CONFIGURATION.items():
                    if environment.get(key) != expected:
                        raise RuntimeError("DSS_REMOTE_PILOT_CONFIGURATION_INVALID")
                base_url = str(
                    environment.get("AELEV_DSS_REMOTE_PROVIDER_BASE_URL", "")
                )
                parsed = urlsplit(base_url)
                try:
                    provider_port = parsed.port
                except ValueError as error:
                    raise RuntimeError(
                        "DSS_REMOTE_PILOT_CONFIGURATION_INVALID"
                    ) from error
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                    or provider_port not in {None, 443}
                    or parsed.path.rstrip("/") != "/compatible-mode/v1"
                    or parsed.query
                    or parsed.fragment
                    or not (
                        REMOTE_WORKSPACE_HOST.fullmatch(parsed.hostname.lower())
                        or REMOTE_TRIAL_HOST.fullmatch(parsed.hostname.lower())
                        or parsed.hostname.lower() in REMOTE_LEGACY_HOSTS
                    )
                ):
                    raise RuntimeError("DSS_REMOTE_PILOT_CONFIGURATION_INVALID")
                identity = urlsplit(
                    str(
                        environment.get(
                            "AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID", ""
                        )
                    )
                )
                try:
                    identity_port = identity.port
                except ValueError as error:
                    raise RuntimeError(
                        "DSS_REMOTE_PILOT_CONFIGURATION_INVALID"
                    ) from error
                if (
                    identity.scheme != "spiffe"
                    or not identity.hostname
                    or identity.username
                    or identity.password
                    or identity_port is not None
                    or identity.path in {"", "/"}
                    or identity.query
                    or identity.fragment
                ):
                    raise RuntimeError("DSS_REMOTE_PILOT_CONFIGURATION_INVALID")
    return raw


def run(action: str, env_file: Path, timeout: int) -> None:
    docker = _docker()
    info, endpoint = _local_engine(docker)
    compute_mode = _compute_mode(env_file)
    command = _compose(docker, endpoint, env_file, compute_mode)
    _execute(command + ["version"], capture=True)
    configuration = _configuration(command, compute_mode)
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
                "compute_mode": compute_mode,
                "services": sorted(configuration["services"]),
                "started": action == "start",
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
    args = parser.parse_args()
    if not 1 <= args.timeout <= 1800:
        raise SystemExit("DSS_COMPUTE_TIMEOUT_INVALID")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run(args.action, args.env_file, args.timeout)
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
