"""Run the own training/connection regression on disposable PostgreSQL only."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

IMAGE = (
    "postgres:17.6-bookworm@sha256:"
    "f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3"
)
SERVICE = Path(__file__).resolve().parents[1]


def docker(*arguments: str) -> bytes:
    endpoint = os.environ.get("DOCKER_HOST", "")
    if re.fullmatch(r"unix:///[^,\r\n\x00]+", endpoint) is None:
        raise ValueError("ASC_TEST_LOCAL_DOCKER_REQUIRED")
    result = subprocess.run(
        ["docker", "--host", endpoint, *arguments],
        capture_output=True,
        check=False,
        timeout=90,
    )
    if result.returncode:
        raise ValueError("ASC_TEST_DOCKER_OPERATION_FAILED")
    return result.stdout


def main() -> int:
    run = uuid.uuid4().hex
    name = "asc-connection-test-" + run[:12]
    labels = {"io.aelev.owner": "advance-screening-test", "io.aelev.test-run": run}
    network = name + "-network"
    container: str | None = None
    created_network = False
    try:
        docker("image", "inspect", IMAGE)
        used: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        identifiers = docker("network", "ls", "-q").decode().splitlines()
        records: list[dict[str, Any]] = json.loads(
            docker("network", "inspect", *identifiers)
        )
        for record in records:
            ipam: dict[str, Any] = record.get("IPAM") or {}
            configurations: list[dict[str, Any]] = ipam.get("Config") or []
            for configuration in configurations:
                if configuration.get("Subnet"):
                    used.append(
                        ipaddress.ip_network(configuration["Subnet"], strict=False)
                    )
        subnet = next(
            candidate
            for candidate in ipaddress.ip_network("10.254.0.0/16").subnets(
                new_prefix=24
            )
            if not any(candidate.overlaps(other) for other in used)
        )
        if docker("network", "ls", "-q", "--filter", "name=^" + network + "$").strip():
            raise ValueError("ASC_TEST_EXISTING_NETWORK_REFUSED")
        # Docker internal bridges do not expose the loopback published port.
        # This separate bridge has no working peers, ICC or outgoing NAT.
        network_args = [
            "network",
            "create",
            "--subnet",
            str(subnet),
            "--opt",
            "com.docker.network.bridge.enable_icc=false",
            "--opt",
            "com.docker.network.bridge.enable_ip_masquerade=false",
        ]
        for key, value in labels.items():
            network_args += ["--label", key + "=" + value]
        docker(*network_args, network)
        created_network = True
        if docker("ps", "-aq", "--filter", "name=^/" + name + "$").strip():
            raise ValueError("ASC_TEST_EXISTING_CONTAINER_REFUSED")
        command = [
            "run",
            "-d",
            "--name",
            name,
            "--network",
            network,
            "--read-only",
            "--memory",
            "256m",
            "--cpus",
            "0.5",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/var/lib/postgresql/data:size=192m,mode=700",
            "--tmpfs",
            "/var/run/postgresql:size=8m,mode=1777",
            "--tmpfs",
            "/tmp:size=16m,mode=1777",
            "--publish",
            "127.0.0.1::5432",
            "--env",
            "POSTGRES_DB=test_ass",
            "--env",
            "POSTGRES_HOST_AUTH_METHOD=trust",
        ]
        for key, value in labels.items():
            command += ["--label", key + "=" + value]
        container = (
            docker(
                *command, IMAGE, "-c", "shared_buffers=16MB", "-c", "max_connections=20"
            )
            .decode()
            .strip()
        )
        if re.fullmatch(r"[a-f0-9]{64}", container) is None:
            raise ValueError("ASC_TEST_CONTAINER_ID_INVALID")
        deadline = time.monotonic() + 90
        while True:
            try:
                result = subprocess.run(
                    [
                        "docker",
                        "--host",
                        os.environ["DOCKER_HOST"],
                        "exec",
                        container,
                        "pg_isready",
                        "-U",
                        "postgres",
                        "-d",
                        "test_ass",
                    ],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                if result.returncode == 0:
                    break
            except subprocess.TimeoutExpired:
                # Slow Docker exec is not evidence that PostgreSQL is ready.
                pass
            if time.monotonic() >= deadline:
                raise ValueError("ASC_TEST_POSTGRES_NOT_READY")
            time.sleep(1)
        record = json.loads(docker("inspect", container))[0]
        if any(m.get("Type") in {"volume", "bind"} for m in record.get("Mounts", [])):
            raise ValueError("ASC_TEST_PERSISTENT_MOUNT_REFUSED")
        ports = record["NetworkSettings"]["Ports"]["5432/tcp"]
        if len(ports) != 1 or ports[0]["HostIp"] != "127.0.0.1":
            raise ValueError("ASC_TEST_PORT_SCOPE_INVALID")
        port = int(ports[0]["HostPort"])
        if not 1024 <= port <= 65535:
            raise ValueError("ASC_TEST_PORT_SCOPE_INVALID")
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("AELEV_", "PG"))
        }
        environment["AELEV_ASC_TEST_DATABASE_URL"] = (
            f"postgresql+psycopg://postgres@127.0.0.1:{port}/test_ass"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "test/test_learning_cycle.py",
                "test/test_training.py",
                "test/test_connection_handoff.py",
                "test/test_compute_connection_tls.py",
                "-o",
                "addopts=",
                "-q",
                "-ra",
                "--tb=short",
            ],
            cwd=SERVICE,
            env=environment,
            check=False,
        )
        return result.returncode
    finally:
        if container is None:
            # Docker can create the shell before run fails (e.g. port setup).
            found = (
                docker("ps", "-aq", "--no-trunc", "--filter", "name=^/" + name + "$")
                .decode()
                .splitlines()
            )
            if len(found) > 1:
                raise ValueError("ASC_TEST_CLEANUP_SCOPE_CHANGED")
            if found:
                container = found[0]
        if container is not None:
            current = json.loads(docker("inspect", container))[0]
            if current.get("Id") != container or any(
                current.get("Config", {}).get("Labels", {}).get(k) != v
                for k, v in labels.items()
            ):
                raise ValueError("ASC_TEST_CLEANUP_SCOPE_CHANGED")
            docker("rm", "--force", container)
        if created_network:
            current = json.loads(docker("network", "inspect", network))[0]
            if current.get("Name") != network or any(
                current.get("Labels", {}).get(k) != v for k, v in labels.items()
            ):
                raise ValueError("ASC_TEST_CLEANUP_SCOPE_CHANGED")
            docker("network", "rm", network)
        sys.stdout.write(
            json.dumps(
                {
                    "owner": "advance-screening-test",
                    "name": name,
                    "cleanup_complete": True,
                }
            )
            + "\n"
        )


if __name__ == "__main__":
    raise SystemExit(main())
