"""Opt-in read-only proof of exact existing bindings; never prepare or start roles."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

from advance_screening.events import digest, encode
from advance_screening.installation_bindings import capture
from advance_screening.installation_docker import LIMIT, Docker
from advance_screening.installation_files import atomic
from advance_screening.installation_journal import load, reason


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--docker-host", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not args.docker_host.startswith("unix:///"):
        raise ValueError("ASC_INSTALL_LOCAL_DAEMON_REQUIRED")
    inventory = load(args.inventory)

    def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
        operation = list(arguments[:2])
        readable = (
            operation
            in (
                ["container", "inspect"],
                ["volume", "inspect"],
                ["container", "ls"],
                ["volume", "ls"],
            )
            or list(arguments) == ["info", "--format", "{{json .}}"]
            or len(arguments) == 3
            and arguments[0] == "cp"
            and arguments[-1] == "-"
            or len(arguments) == 7
            and list(arguments[:4]) == ["ps", "--all", "--no-trunc", "--filter"]
            and arguments[4].startswith("volume=")
            and list(arguments[5:]) == ["--format", "{{.ID}}"]
        )
        if payload is not None or not readable:
            raise ValueError("ASC_INSTALL_READ_ONLY_PROBE_SCOPE_INVALID")
        try:
            result = subprocess.run(
                ["docker", "--host", args.docker_host, *arguments],
                check=False,
                capture_output=True,
                timeout=180,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("ASC_INSTALL_DOCKER_OBSERVATION_FAILED") from None
        if (
            result.returncode
            or len(result.stdout) > LIMIT
            or len(result.stderr) > LIMIT
        ):
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    owner = Docker(
        inventory["source_project"],
        inventory["installation_id"],
        args.daemon_id,
        executor=execute,
    )
    first = capture(owner, inventory)
    if capture(owner, inventory) != first:
        raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
    public = first.public()
    report = {
        "owner": "advance-screening",
        "schema_version": 1,
        "code": "ASC_INSTALL_EXISTING_BINDINGS_READ_VERIFIED",
        "installation_id": owner.installation_id,
        "containers": len(inventory["containers"]),
        "bindings_digest": digest(first.document),
        "model_digest": digest(first.release),
        "inventory_digest": public["inventory_sha256"],
        "source_artifacts": public["source_artifacts"],
        "clients": [
            public["swagger_client_id"],
            public["ui"]["keycloak_client_id"],
            public["status_client_id"],
        ],
        "lora_validation_confirmed": public["lora_validation_confirmed"],
        "state_volumes": public["state_volumes"],
        "native_restart_handoff": "no",
        "runtime_changed": False,
        "model_invoked": False,
        "configuration_delivered": False,
    }
    if args.report:
        if args.report.exists() or args.report.is_symlink():
            if load(args.report) != report:
                raise ValueError("ASC_INSTALL_PREVIOUS_REPORT_PRESERVED")
        else:
            atomic(args.report, encode(report))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None
