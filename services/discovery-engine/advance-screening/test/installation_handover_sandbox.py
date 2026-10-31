"""Explicit nine-container proof; never discovers or mutates the working stand."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import collect
from advance_screening.installation_scope import ROLES, SQL_ROLES
from advance_screening.json_codec import encode

SERVICE = Path(__file__).resolve().parents[1]


def prove(
    root: Path,
    image: str,
    fixture: str,
    endpoint: str,
    *,
    training_writers_first: bool = False,
) -> dict[str, Any]:
    if (
        root.exists()
        or not root.is_absolute()
        or any(path.is_symlink() for path in (root, *root.parents))
        or not endpoint.startswith("unix:///")
        or any(
            re.fullmatch(r"sha256:[a-f0-9]{64}", value) is None
            for value in (image, fixture)
        )
    ):
        raise ValueError("FRESH_LOCAL_PROOF_REQUIRED")
    root.mkdir(parents=True, mode=0o700)
    base = ["docker", "--host", endpoint]
    project = "asc-handover-proof-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())
    containers: list[str] = []
    volumes: list[str] = []
    complete = False

    def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
        result = subprocess.run(
            base + list(arguments), input=payload, capture_output=True, timeout=300
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    daemon = json.loads(execute(["info", "--format", "{{json .}}"], None))["ID"]
    (root / "selection.json").write_bytes(
        encode(
            {
                "project": project,
                "installation_id": installation,
                "daemon_id": daemon,
                "image": image,
                "fixture_image": fixture,
            }
        )
    )
    docker = Docker(project, installation, daemon, executor=execute)
    operator = docker.volume("operator")
    volumes.append(operator)
    try:
        state: dict[str, tuple[str, str]] = {}
        for role, target in (
            ("status-data", "/var/lib/aelev-status"),
            ("telemetry-data", "/var/lib/delivery"),
        ):
            name = docker.volume(role)
            volumes.append(name)
            state[role] = (name, target)
            execute(
                [
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--cap-add",
                    "CHOWN",
                    "--user",
                    "0:0",
                    "--mount",
                    "type=volume,src=" + name + ",dst=/data",
                    "--entrypoint",
                    "python",
                    image,
                    "-I",
                    "-S",
                    "-c",
                    "import os,pathlib;p=pathlib.Path('/data');"
                    "assert not any(p.iterdir());os.chown(p,10001,10001)",
                ],
                None,
            )
        targets: list[dict[str, str]] = []
        for role in sorted(ROLES):
            if role in SQL_ROLES:
                command = [
                    "--entrypoint",
                    "python",
                    fixture,
                    "-m",
                    "advance_screening.runtime",
                    role,
                ]
            elif role == "status-publisher":
                command = [
                    "--entrypoint",
                    "python",
                    fixture,
                    "-m",
                    "advance_screening.status_publisher",
                    "run",
                ]
            elif role == "telemetry-sender":
                command = [
                    "--entrypoint",
                    "python",
                    fixture,
                    "/opt/aelev/delivery.py",
                    "run",
                    "--config",
                    "/etc/aelev/sender.local.json",
                ]
            else:
                command = [
                    "--entrypoint",
                    "/docker-entrypoint.sh",
                    fixture,
                    "nginx",
                    "-g",
                    "daemon off;",
                ]
            arguments = [
                "run",
                "--detach",
                "--name",
                project + "-" + role,
                "--label",
                "io.aelev.owner=advance-screening",
                "--label",
                "com.docker.compose.project=" + project,
                "--label",
                "com.docker.compose.service=advance-screening-" + role,
                "--label",
                "com.docker.compose.config-hash=" + "b" * 64,
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "64m",
                "--pids-limit",
                "32",
                "--restart",
                "no",
                "--no-healthcheck",
                "--tmpfs",
                "/tmp:size=8m,mode=1777",
                "--env",
                "AELEV_ASC_MODE=SERVICE",
                "--env",
                "AELEV_ASC_DATABASE_URL_FILE=/run/secrets/database/url",
                "--env",
                "AELEV_ASC_FIXTURE_ROLE=" + role,
            ]
            key = {
                "status-publisher": "status-data",
                "telemetry-sender": "telemetry-data",
            }.get(role)
            if key:
                name, target = state[key]
                arguments += ["--mount", "type=volume,src=" + name + ",dst=" + target]
            identifier = execute(arguments + command, None).decode().strip()
            containers.append(identifier)
            targets.append(
                {"role": role, "container_id": identifier, "image_id": fixture}
            )
            deadline = time.monotonic() + 60
            while True:
                result = subprocess.run(
                    base
                    + [
                        "exec",
                        identifier,
                        "python",
                        "-I",
                        "-S",
                        "-c",
                        "import pathlib;raise SystemExit(not "
                        "pathlib.Path('/tmp/fixture-ready').exists())",
                    ],
                    capture_output=True,
                    timeout=15,
                )
                if result.returncode == 0:
                    break
                if time.monotonic() >= deadline:
                    raise ValueError("HANDOVER_FIXTURE_NOT_READY")
                time.sleep(0.2)
        inventory = collect(
            docker,
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": installation,
                "project": project,
                "targets": targets,
            },
        )
        recovery: dict[str, Any] = {
            "schema_version": 1,
            "daemon_id": daemon,
            "targets": {},
        }
        for row in inventory["containers"]:
            recovery["targets"][row["name"].removeprefix("/")] = {
                "expected": {
                    "id": row["container_id"],
                    "image": row["image_id"],
                    "project": project,
                    "service": "advance-screening-" + row["role"],
                    "config_hash": "b" * 64,
                },
                "attempts": 3,
                "native_count": row["restart_count"],
                "policy_limit": 3,
                "blocked": True,
                "code": "OPERATOR_SUSPENDED",
                "target_digest": "d" * 64,
            }
        request = root / "request.json"
        request.write_bytes(
            encode(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "inventory": inventory,
                    "recovery": recovery,
                    "image_id": image,
                }
            )
        )
        request.chmod(0o600)

        def invoke(*stages: str) -> subprocess.CompletedProcess[bytes]:
            command = [
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "256m",
                "--pids-limit",
                "64",
                "--label",
                "io.aelev.owner=advance-screening",
                "--user",
                "0:0",
                "--mount",
                "type=volume,src=" + operator + ",dst=/var/lib/aelev-installation",
                "--mount",
                "type=bind,src="
                + endpoint.removeprefix("unix://")
                + ",dst=/var/run/docker.sock,readonly",
                "--mount",
                "type=bind,src=" + str(request) + ",dst=/run/request.json,readonly",
                "--mount",
                "type=bind,src="
                + str(SERVICE / "test/installation_handover_operator_fixture.py")
                + ",dst=/run/proof.py,readonly",
                "--entrypoint",
                "python",
                image,
                "/run/proof.py",
                "--request",
                "/run/request.json",
                "--daemon-id",
                daemon,
                *stages,
            ]
            return subprocess.run(base + command, capture_output=True, timeout=660)

        flags = ["--training-writers-only"] if training_writers_first else []
        first = invoke(*flags)
        if first.returncode != 1 or b"ASC_INSTALL_DOCKER_DEADLINE" not in first.stderr:
            raise ValueError("HANDOVER_LOST_ACK_NOT_CONFIRMED")
        second = invoke(*flags)
        if second.returncode:
            raise ValueError("HANDOVER_RECOVERY_UNCONFIRMED")
        third = invoke(*flags)
        if third.returncode or second.stdout != third.stdout:
            raise ValueError("HANDOVER_REPEAT_CHANGED")
        if training_writers_first:
            partial = json.loads(second.stdout)
            if (
                set(partial["stopped"]) != {"api", "trainer"}
                or partial["runtime_switched"]
                or partial["queue_resumed"]
            ):
                raise ValueError("HANDOVER_PARTIAL_RESULT_INVALID")
            for row in inventory["containers"]:
                current = docker.inspect("container", row["container_id"])
                if current is None or current["State"]["Running"] != (
                    row["role"] not in {"api", "trainer"}
                ):
                    raise ValueError("HANDOVER_PARTIAL_STOP_SCOPE_CHANGED")
            checked = invoke("--verify-training-writers")
            if checked.returncode or checked.stdout != second.stdout:
                raise ValueError("HANDOVER_PARTIAL_VERIFICATION_FAILED")
            final = invoke()
            if final.returncode:
                raise ValueError("HANDOVER_PARTIAL_CONTINUATION_FAILED")
            repeated = invoke()
            if repeated.returncode or final.stdout != repeated.stdout:
                raise ValueError("HANDOVER_PARTIAL_CONTINUATION_CHANGED")
            report = json.loads(final.stdout)
            if any(
                report["stopped"][role] != value
                for role, value in partial["stopped"].items()
            ):
                raise ValueError("HANDOVER_WRITER_STOP_PROOF_CHANGED")
        else:
            report = json.loads(second.stdout)
        if len(report["stopped"]) != 9 or report["queue_resumed"]:
            raise ValueError("HANDOVER_RESULT_INVALID")
        for identifier in containers:
            row = docker.inspect("container", identifier)
            if (
                row is None
                or row["State"]["Running"]
                or row["State"]["ExitCode"] != 0
                or row["RestartCount"]
            ):
                raise ValueError("HANDOVER_STOP_NOT_CLEAN")
        count = execute(
            [
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--mount",
                "type=volume,src=" + operator + ",dst=/data,readonly",
                "--entrypoint",
                "python",
                image,
                "-I",
                "-S",
                "-c",
                "from pathlib import Path;print(len("
                "Path('/data/fixture-dispatches.txt').read_text().splitlines()))",
            ],
            None,
        )
        if count.strip() != b"9":
            raise ValueError("HANDOVER_REDISPATCH_DETECTED")
        result = {
            "owner": "advance-screening",
            "project": project,
            "daemon_id": daemon,
            "image": image,
            "fixture_image": fixture,
            "containers": containers,
            "lost_ack_reconciled": True,
            "stop_dispatches": 9,
            "clean_stops": 9,
            "archives": report["state_archives"],
            "recovery_receipt_is_software_fixture": True,
            "training_writers_first": training_writers_first,
            "sql_guard_is_software_fixture": training_writers_first,
            "working_runtime_changed": False,
            "queue_resumed": False,
        }
        (root / "result.json").write_bytes(encode(result))
        (root / "result.json").chmod(0o600)
        complete = True
        return result
    finally:
        if complete:
            for identifier in containers:
                row = docker.inspect("container", identifier)
                if (
                    row is None
                    or row["Config"]["Labels"].get("com.docker.compose.project")
                    != project
                    or row["State"]["Running"]
                ):
                    raise ValueError("HANDOVER_FIXTURE_CLEANUP_UNCONFIRMED")
                execute(["container", "rm", identifier], None)
            for role in ("state-backup",):
                name = docker.resource_name(role)
                if docker.inspect("volume", name) is not None:
                    docker.require_owned("volume", name, role)
                    volumes.append(name)
            for name in volumes:
                execute(["volume", "rm", name], None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--training-writers-first", action="store_true")
    args = parser.parse_args()
    result = prove(
        args.root,
        args.image,
        args.fixture_image,
        args.endpoint,
        training_writers_first=args.training_writers_first,
    )
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
