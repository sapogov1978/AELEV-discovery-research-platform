"""Exact owner requests for the public bounded-recovery operator interface."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any, Literal, cast

from .installation_docker import Docker
from .installation_inventory import ROLES, container
from .installation_journal import load


def capture(docker: Docker, inventory: dict[str, Any]) -> dict[str, Any]:
    """Compile the nine proven predecessors without reading provider storage."""
    members = inventory.get("containers", [])
    if (
        inventory.get("owner") != "advance-screening"
        or inventory.get("installation_id") != docker.installation_id
        or inventory.get("source_project") != docker.project
        or len(members) != len(ROLES)
        or {row["role"] for row in members} != ROLES
    ):
        raise ValueError("ASC_INSTALL_RECOVERY_SCOPE_INVALID")
    targets: list[dict[str, Any]] = []
    for snapshot in sorted(members, key=lambda row: row["role"]):
        proof = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        before = docker.inspect("container", snapshot["container_id"])
        if before is None or container(before, proof, docker.project) != snapshot:
            raise ValueError("ASC_INSTALL_RECOVERY_PREDECESSOR_CHANGED")
        labels = before["Config"]["Labels"]
        targets.append(
            {
                "name": snapshot["name"].removeprefix("/"),
                "expected": {
                    "id": snapshot["container_id"],
                    "image": snapshot["image_id"],
                    "project": docker.project,
                    "service": labels["com.docker.compose.service"],
                    "config_hash": labels["com.docker.compose.config-hash"],
                },
            }
        )
    # Repeat every source check after assembling the complete request. No
    # partial registration, secret, queue command or provider module is imported.
    for snapshot in members:
        proof = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        after = docker.inspect("container", snapshot["container_id"])
        if after is None or container(after, proof, docker.project) != snapshot:
            raise ValueError("ASC_INSTALL_RECOVERY_PREDECESSOR_CHANGED")
    daemon = docker.json("info", "--format", "{{json .}}").get("ID")
    return {
        "schema_version": 1,
        "daemon_id": daemon,
        "action": "status",
        "targets": targets,
    }


def command(
    captured: dict[str, Any],
    action: Literal["status", "suspend", "replace"],
    *,
    replacements: dict[str, tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """The installer cannot reset, enroll, restart or increase a lifetime budget."""
    value = json.loads(json.dumps(captured))
    if value.get("action") != "status" or action not in {
        "status",
        "suspend",
        "replace",
    }:
        raise ValueError("ASC_INSTALL_RECOVERY_ACTION_INVALID")
    value["action"] = action
    if action == "replace":
        if replacements is None or set(replacements) != {
            v["name"] for v in value["targets"]
        }:
            raise ValueError("ASC_INSTALL_RECOVERY_REPLACEMENTS_INVALID")
        for row in value["targets"]:
            count, image = replacements[row["name"]]
            row.update(previous_native_count=count, replacement_image=image)
    elif replacements is not None:
        raise ValueError("ASC_INSTALL_RECOVERY_REPLACEMENTS_INVALID")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        inventory = load(args.inventory)
        docker = Docker(
            inventory["source_project"], inventory["installation_id"], args.daemon_id
        )
        value = capture(docker, inventory)
    except (OSError, ValueError, KeyError, TypeError):
        sys.stderr.write('{"code":"ASC_INSTALL_RECOVERY_SCOPE_UNCONFIRMED"}\n')
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(value, sort_keys=True) + "\n")


def execute(
    captured: dict[str, Any],
    *,
    project: str,
    endpoint: str,
    image: str,
    cache: Path,
    state: Path,
) -> dict[str, Any]:
    """Native coordinator delegates to the independently delivered operator."""
    host = Path(__file__).resolve().parents[2] / "host-runtime"
    sys.path.insert(0, str(host))
    client = importlib.import_module("asc_host_recovery").RecoveryOperator(
        endpoint=endpoint,
        daemon_id=captured["daemon_id"],
        project=project,
        cache=cache,
    )
    return cast(dict[str, Any], client.run(captured, image=image, state=state))


if __name__ == "__main__":
    main()
