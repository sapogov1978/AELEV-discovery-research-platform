"""Preserve observed own attachments without adopting or mutating provider networks."""

from __future__ import annotations

import re
from typing import Any, cast

from .events import encode, object_value
from .installation_docker import Docker
from .installation_inventory import ROLES, container

EXTENSION = "x-aelev-source-networks"
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}"
IDENTIFIER = r"[a-f0-9]{64}"
FIELDS = (
    "Name",
    "Id",
    "Driver",
    "Scope",
    "Internal",
    "EnableIPv6",
    "Attachable",
    "Ingress",
    "IPAM",
    "Options",
    "Labels",
)


def metadata(record: dict[str, Any]) -> dict[str, Any]:
    """Exclude endpoints of other consumers and changing network counters."""
    if (
        re.fullmatch(NAME, record.get("Name", "")) is None
        or re.fullmatch(IDENTIFIER, record.get("Id", "")) is None
        or record.get("Driver") != "bridge"
        or record.get("Scope") != "local"
        or record.get("Ingress") is not False
        or record.get("ConfigOnly", False) is not False
        or any(type(record.get(key)) is not bool for key in FIELDS[4:8])
        or not isinstance(record.get("IPAM"), dict)
        or any(
            not isinstance(record.get(key) or {}, dict) for key in ("Options", "Labels")
        )
    ):
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    value = {key: record.get(key) for key in FIELDS}
    if len(encode(value)) > 32768:
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    return value


def checked(value: dict[str, Any]) -> dict[str, Any]:
    """A projection alone grants no network access; it must match live metadata."""
    if set(value) != {"networks", "roles"} or set(value["roles"]) != ROLES:
        raise ValueError("ASC_INSTALL_SOURCE_NETWORKS_NOT_VERIFIED")
    networks = object_value(value["networks"])
    if not 1 <= len(networks) <= 32:
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    used: set[str] = set()
    for name, record in networks.items():
        if metadata(object_value(record)) != record or record["Name"] != name:
            raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    if len({row["Id"] for row in networks.values()}) != len(networks):
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    for attachments in value["roles"].values():
        if not isinstance(attachments, dict) or not attachments:
            raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
        attachments = cast(dict[str, Any], attachments)
        for name, endpoint in attachments.items():
            endpoint = object_value(endpoint)
            aliases: Any = endpoint.get("aliases")
            if (
                name not in networks
                or set(endpoint) != {"network_id", "aliases"}
                or endpoint["network_id"] != networks[name]["Id"]
                or not isinstance(aliases, list)
                or len(cast(list[Any], aliases)) > 32
                or any(
                    not isinstance(alias, str) or re.fullmatch(NAME, alias) is None
                    for alias in cast(list[Any], aliases)
                )
                or aliases != sorted(set(cast(list[str], aliases)))
            ):
                raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
            used.add(name)
    if used != set(networks):
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
    return value


def verify(docker: Docker, value: dict[str, Any]) -> None:
    """A recreated same-name network is a different resource, never a substitute."""
    checked(value)
    for name, expected in value["networks"].items():
        current = docker.inspect("network", name)
        if current is None or metadata(current) != expected:
            raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")


def capture(docker: Docker, inventory: dict[str, Any]) -> dict[str, Any]:
    """Read exact own attachments; inspect provider metadata, not provider storage."""
    if (
        inventory["installation_id"] != docker.installation_id
        or inventory["source_project"] != docker.project
    ):
        raise ValueError("ASC_INSTALL_SOURCE_NETWORK_SCOPE_INVALID")
    result: dict[str, Any] = {"networks": {}, "roles": {}}
    for source in inventory["containers"]:
        target = {key: source[key] for key in ("role", "container_id", "image_id")}
        raw = docker.inspect("container", source["container_id"])
        if raw is None or container(raw, target, docker.project) != source:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        endpoints = object_value(raw.get("NetworkSettings", {}).get("Networks"))
        attachments: dict[str, Any] = {}
        for name, endpoint in endpoints.items():
            endpoint = object_value(endpoint)
            record = docker.inspect("network", name)
            if record is None:
                raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")
            network = metadata(record)
            members = object_value(record.get("Containers") or {})
            member = object_value(members.get(source["container_id"], {}))
            if (
                network["Id"] != endpoint.get("NetworkID")
                or not endpoint.get("EndpointID")
                or member.get("EndpointID") != endpoint["EndpointID"]
                or endpoint.get("IPAMConfig") not in (None, {})
                or endpoint.get("DriverOpts") not in (None, {})
                or endpoint.get("Links") not in (None, [])
                or endpoint.get("GwPriority", 0) != 0
                or not isinstance(endpoint.get("Aliases") or [], list)
                or name in result["networks"]
                and result["networks"][name] != network
            ):
                raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")
            result["networks"][name] = network
            attachments[name] = {
                "network_id": network["Id"],
                "aliases": sorted(set(endpoint.get("Aliases") or [])),
            }
        result["roles"][source["role"]] = attachments
    checked(result)
    verify(docker, result)
    return result


def preserve(model: dict[str, Any], value: dict[str, Any]) -> None:
    """Keep each role's exact previous reachability, not the union of all roles."""
    checked(value)
    keys = {name: "asc-source-" + row["Id"] for name, row in value["networks"].items()}
    for name, key in keys.items():
        model["networks"][key] = {"name": name, "external": True}
    for role, attachments in value["roles"].items():
        service = model["services"]["advance-screening-" + role]
        if "network_mode" in service:
            raise ValueError("ASC_INSTALL_SOURCE_NETWORK_INVALID")
        service["networks"] = {
            keys[name]: {"aliases": endpoint["aliases"]}
            for name, endpoint in attachments.items()
        }
    model[EXTENSION] = value


def identifiers(model: dict[str, Any], role: str) -> dict[str, str]:
    """Return only this role's pinned endpoints for the restricted create API."""
    if EXTENSION not in model:
        return {}
    value = checked(object_value(model[EXTENSION]))
    return {name: row["network_id"] for name, row in value["roles"][role].items()}
