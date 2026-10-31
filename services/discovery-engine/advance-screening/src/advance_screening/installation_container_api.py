"""Create an exact compiled service without Compose adopting retired predecessors."""

from __future__ import annotations

import http.client
import json
import re
import socket
from decimal import Decimal
from typing import Any, cast
from urllib.parse import urlencode

from .compute_selection import gpu_identifier
from .events import object_value
from .installation_scope import ROLES
from .json_codec import encode

KEYS = {
    "image",
    "container_name",
    "labels",
    "entrypoint",
    "command",
    "environment",
    "read_only",
    "restart",
    "cap_drop",
    "security_opt",
    "user",
    "group_add",
    "healthcheck",
    "tmpfs",
    "volumes",
    "networks",
    "network_mode",
    "ports",
    "depends_on",
    "profiles",
    "mem_limit",
    "cpus",
    "pids_limit",
    "init",
    "stop_grace_period",
    "extra_hosts",
    "working_dir",
    "stop_signal",
    "deploy",
}


def device_requests(service: dict[str, Any], *, compute: bool) -> list[dict[str, Any]]:
    if "deploy" not in service:
        return []
    try:
        deploy = object_value(service["deploy"])
        resources = object_value(deploy["resources"])
        reservations = object_value(resources["reservations"])
        devices = reservations["devices"]
        if (
            not compute
            or set(deploy) - {"resources", "placement"}
            or ("placement" in deploy and deploy["placement"] != {})
            or set(resources) != {"reservations"}
            or set(reservations) != {"devices"}
            or not isinstance(devices, list)
            or len(cast(list[Any], devices)) != 1
        ):
            raise ValueError
        device = object_value(cast(list[Any], devices)[0])
        if (
            set(device) != {"driver", "device_ids", "capabilities"}
            or device["driver"] != "nvidia"
            or device["capabilities"] != ["gpu"]
            or not isinstance(device["device_ids"], list)
            or len(cast(list[Any], device["device_ids"])) != 1
        ):
            raise ValueError
        result: list[dict[str, Any]] = [
            {
                "Driver": "nvidia",
                "Count": 0,
                "DeviceIDs": [gpu_identifier(device["device_ids"][0])],
                "Capabilities": [["gpu"]],
                "Options": {},
            }
        ]
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID") from None


def validate_device_requests(value: Any, *, compute: bool) -> None:
    if value in (None, []):
        return
    if not compute or not isinstance(value, list) or len(cast(list[Any], value)) != 1:
        raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID")
    request = object_value(cast(list[Any], value)[0])
    expected: dict[str, Any] = {
        "Driver": "nvidia",
        "Count": 0,
        "DeviceIDs": request.get("DeviceIDs"),
        "Capabilities": [["gpu"]],
        "Options": {},
    }
    if (
        request != expected
        or type(request.get("Count")) is not int
        or not isinstance(request.get("DeviceIDs"), list)
        or len(request["DeviceIDs"]) != 1
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID")
    gpu_identifier(request["DeviceIDs"][0])


def duration(value: Any) -> int:
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9]+(?:\.[0-9]+)?(?:ns|us|ms|s|m|h))+", value
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_DURATION_INVALID")
    units = {
        "ns": 1,
        "us": 1000,
        "ms": 10**6,
        "s": 10**9,
        "m": 60 * 10**9,
        "h": 3600 * 10**9,
    }
    result = sum(
        Decimal(number) * units[unit]
        for number, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)(ns|us|ms|s|m|h)", value)
    )
    if result != int(result) or not 0 <= result < 2**63:
        raise ValueError("ASC_INSTALL_CONTAINER_DURATION_INVALID")
    return int(result)


def ports(service: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    result: dict[str, list[dict[str, str]]] = {}
    for row in service.get("ports", []):
        result.setdefault(
            str(row["target"]) + "/" + row.get("protocol", "tcp"), []
        ).append(
            {
                "HostIp": row.get("host_ip", ""),
                "HostPort": str(row["published"]),
            }
        )
    return result


def specification(
    service: dict[str, Any],
    model: dict[str, Any],
    *,
    labels: dict[str, str],
    compute: bool = False,
) -> dict[str, Any]:
    """Translate only known canonical fields; never add a second runtime recipe."""
    if (
        set(service) - KEYS
        or service.get("read_only") is not True
        or service.get("restart") != ("on-failure:3" if compute else "no")
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_RECIPE_UNSUPPORTED")
    environment = object_value(service.get("environment") or {})
    if any(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) is None
        or not isinstance(v, str)
        or any(c in v for c in "\r\n\x00")
        for k, v in environment.items()
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_ENVIRONMENT_INVALID")
    host: dict[str, Any] = {
        "ReadonlyRootfs": True,
        "Privileged": False,
        "RestartPolicy": (
            {"Name": "on-failure", "MaximumRetryCount": 3}
            if compute
            else {"Name": "no", "MaximumRetryCount": 0}
        ),
        "CapDrop": service.get("cap_drop") or [],
        "SecurityOpt": service.get("security_opt") or [],
        "GroupAdd": service.get("group_add") or [],
        "PortBindings": ports(service),
        "Mounts": [],
        "Tmpfs": {},
    }
    requests = device_requests(service, compute=compute)
    if requests:
        host["DeviceRequests"] = requests
    for row in service.get("volumes", []):
        if (
            row.get("type") != "volume"
            or model["volumes"][row["source"]].get("external") is not True
        ):
            raise ValueError("ASC_INSTALL_CONTAINER_EXTERNAL_VOLUME_REQUIRED")
        options: dict[str, Any] = {"NoCopy": True}
        extra = object_value(row.get("volume", {}))
        if set(extra) - {"subpath"}:
            raise ValueError("ASC_INSTALL_CONTAINER_VOLUME_OPTION_UNSUPPORTED")
        if "subpath" in extra:
            path = extra["subpath"]
            if (
                not isinstance(path, str)
                or re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path) is None
            ):
                raise ValueError("ASC_INSTALL_CONTAINER_SUBPATH_INVALID")
            options["Subpath"] = path
        host["Mounts"].append(
            {
                "Type": "volume",
                "Source": model["volumes"][row["source"]]["name"],
                "Target": row["target"],
                "ReadOnly": row.get("read_only", False),
                "VolumeOptions": options,
            }
        )
    for row in service.get("tmpfs", []):
        if not isinstance(row, str):
            raise ValueError("ASC_INSTALL_CONTAINER_TMPFS_INVALID")
        target, separator, tmpfs_options = row.partition(":")
        if (
            not target.startswith("/")
            or any(part in {"", ".", ".."} for part in target.split("/")[1:])
            or any(c in row for c in "\r\n\x00")
            or target in host["Tmpfs"]
        ):
            raise ValueError("ASC_INSTALL_CONTAINER_TMPFS_INVALID")
        host["Tmpfs"][target] = tmpfs_options if separator else ""
    for key, field in (("mem_limit", "Memory"), ("pids_limit", "PidsLimit")):
        if key in service:
            host[field] = int(service[key])
    if "cpus" in service:
        host["NanoCpus"] = int(Decimal(str(service["cpus"])) * 10**9)
    if "init" in service:
        host["Init"] = service["init"]
    if service.get("extra_hosts"):
        host["ExtraHosts"] = [
            key + ":" + value for key, value in service["extra_hosts"].items()
        ]
    endpoints: dict[str, Any] = {}
    for key, settings in service.get("networks", {}).items():
        definition = model["networks"][key]
        if definition.get("external") is not True or (
            settings and set(settings) - {"aliases"}
        ):
            raise ValueError("ASC_INSTALL_CONTAINER_NETWORK_UNSUPPORTED")
        aliases = cast(list[str], object_value(settings or {}).get("aliases") or [])
        endpoints[definition["name"]] = {
            "Aliases": sorted(
                {
                    service["container_name"],
                    labels["com.docker.compose.service"],
                    *aliases,
                }
            )
        }
    if service.get("network_mode") not in {None, "none"}:
        raise ValueError("ASC_INSTALL_CONTAINER_NETWORK_UNSUPPORTED")
    host["NetworkMode"] = next(iter(endpoints), "none")
    result: dict[str, Any] = {
        "Image": service["image"],
        "Env": [k + "=" + v for k, v in sorted(environment.items())],
        "Labels": labels,
        "HostConfig": host,
        "NetworkingConfig": {"EndpointsConfig": endpoints},
        "ExposedPorts": {key: {} for key in host["PortBindings"]},
    }
    for key, field in (
        ("entrypoint", "Entrypoint"),
        ("command", "Cmd"),
        ("user", "User"),
        ("working_dir", "WorkingDir"),
        ("stop_signal", "StopSignal"),
    ):
        if key in service and service[key] is not None:
            result[field] = service[key]
    if "stop_grace_period" in service:
        nanoseconds = duration(service["stop_grace_period"])
        if nanoseconds % 10**9:
            raise ValueError("ASC_INSTALL_CONTAINER_STOP_TIMEOUT_INVALID")
        result["StopTimeout"] = nanoseconds // 10**9
    if "healthcheck" in service:
        health = service["healthcheck"]
        if set(health) - {
            "test",
            "interval",
            "timeout",
            "start_period",
            "start_interval",
            "retries",
        }:
            raise ValueError("ASC_INSTALL_CONTAINER_HEALTHCHECK_UNSUPPORTED")
        result["Healthcheck"] = {"Test": health["test"]}
        for key, field in (
            ("interval", "Interval"),
            ("timeout", "Timeout"),
            ("start_period", "StartPeriod"),
            ("start_interval", "StartInterval"),
        ):
            if key in health:
                result["Healthcheck"][field] = duration(health[key])
        if "retries" in health:
            result["Healthcheck"]["Retries"] = health["retries"]
    return result


class Connection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def create(
    name: str,
    spec: dict[str, Any],
    project: str,
    installation: str,
    *,
    compute: bool = False,
    preserved_networks: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One exact local Engine create, never pull/start/replace or a generic API."""
    preserved = preserved_networks or {}
    endpoints = object_value(spec.get("NetworkingConfig"))["EndpointsConfig"]
    if preserved and (
        compute
        or set(endpoints) != set(preserved)
        or any(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", key) is None
            or re.fullmatch(r"[a-f0-9]{64}", value) is None
            or endpoints[key].get("NetworkID") != value
            for key, value in preserved.items()
        )
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_CREATE_SCOPE_INVALID")
    allowed_networks = (
        set(preserved) if preserved else {project + "_access", project + "_telemetry"}
    )
    if any(
        set(object_value(endpoint))
        - {"Aliases", *({"NetworkID"} if preserved else set())}
        for endpoint in endpoints.values()
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_CREATE_SCOPE_INVALID")
    labels = object_value(spec.get("Labels"))
    host = object_value(spec.get("HostConfig"))
    validate_device_requests(host.get("DeviceRequests"), compute=compute)
    raw_role = labels.get("com.docker.compose.service", "")
    role = (
        raw_role.removeprefix("advance-screening-") if isinstance(raw_role, str) else ""
    )
    if (
        role not in ({"compute-runtime"} if compute else ROLES)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", name) is None
        or labels.get("io.aelev.owner") != "advance-screening"
        or labels.get("io.aelev.installation") != installation
        or labels.get("io.aelev.project") != project
        or labels.get("com.docker.compose.project") != project
        or host.get("ReadonlyRootfs") is not True
        or host.get("Privileged") is not False
        or host.get("CapDrop") != ["ALL"]
        or host.get("SecurityOpt") != ["no-new-privileges:true"]
        or set(host)
        - {
            "ReadonlyRootfs",
            "Privileged",
            "RestartPolicy",
            "CapDrop",
            "SecurityOpt",
            "GroupAdd",
            "PortBindings",
            "Mounts",
            "Tmpfs",
            "Memory",
            "PidsLimit",
            "NanoCpus",
            "Init",
            "ExtraHosts",
            "NetworkMode",
            "DeviceRequests",
        }
        or not isinstance(spec.get("Image"), str)
        or re.fullmatch(r"sha256:[a-f0-9]{64}", spec["Image"]) is None
        or host.get("RestartPolicy")
        != (
            {"Name": "on-failure", "MaximumRetryCount": 3}
            if compute
            else {"Name": "no", "MaximumRetryCount": 0}
        )
        or host.get("NetworkMode") not in {"none", *allowed_networks}
        or set(spec["NetworkingConfig"]["EndpointsConfig"]) - allowed_networks
        or host.get("Binds")
        or any(row.get("Type") != "volume" for row in host.get("Mounts", []))
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_CREATE_SCOPE_INVALID")
    client = Connection("localhost", timeout=120)
    try:
        client.request(
            "POST",
            "/v1.45/containers/create?" + urlencode({"name": name}),
            body=encode(spec),
            headers={"Content-Type": "application/json"},
        )
        response = client.getresponse()
        raw = response.read(65537)
        if response.status != 201 or len(raw) > 65536:
            raise ValueError("ASC_INSTALL_CONTAINER_CREATE_UNCONFIRMED")
        result = object_value(json.loads(raw))
        if re.fullmatch(r"[a-f0-9]{64}", result.get("Id", "")) is None:
            raise ValueError("ASC_INSTALL_CONTAINER_CREATE_UNCONFIRMED")
        return result
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        raise ValueError("ASC_INSTALL_CONTAINER_CREATE_UNCONFIRMED") from None
    finally:
        client.close()
