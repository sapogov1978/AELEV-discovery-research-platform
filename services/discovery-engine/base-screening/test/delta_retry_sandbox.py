"""Run broker-position fault tests against a disposable isolated Kafka only."""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, cast

KAFKA = (
    "apache/kafka:3.9.1@sha256:"
    "4ceccc577f03f51f6af8dbfda55194d0d892f4fa7913ffbded567ce3895622ed"
)


def prove(root: Path, endpoint: str, image: str) -> dict[str, Any]:
    if (
        root.exists()
        or not root.is_absolute()
        or any(p.is_symlink() for p in (root, *root.parents))
        or not endpoint.startswith("unix:///")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("FRESH_LOCAL_SANDBOX_REQUIRED")
    root.mkdir(parents=True, mode=0o700)
    run = str(uuid.uuid4())
    scope = "bss-delta-retry-" + run.replace("-", "")[:12]
    base = ["docker", "--host", endpoint]
    names: list[str] = []
    network: str | None = None
    labels = {"io.aelev.owner": "base-screening-test", "io.aelev.test-run": run}

    def save(name: str, raw: bytes) -> None:
        descriptor = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(raw)

    def execute(*arguments: str, observe: bool = False) -> bytes:
        while True:
            try:
                result = subprocess.run(
                    [*base, *arguments],
                    capture_output=True,
                    timeout=30 if observe else None,
                )
            except subprocess.TimeoutExpired:
                if observe:
                    continue  # Observe the same wait; never resend start/create.
                raise
            if result.returncode:
                save("failure-" + uuid.uuid4().hex + ".log", result.stderr)
                raise ValueError("BSS_KAFKA_SANDBOX_DOCKER_FAILED")
            return result.stdout

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        reply = subprocess.run(
            [*base, kind, "inspect", name],
            capture_output=True,
            timeout=30,
        )
        if reply.returncode:
            if b"No such" in reply.stderr:
                return None
            raise ValueError("BSS_KAFKA_SANDBOX_OBSERVATION_FAILED")
        return json.loads(reply.stdout)[0]

    def create(name: str, arguments: list[str]) -> str:
        names.append(name)  # Lost create ACK is reconciled only by these labels.
        identifier = (
            execute(
                "create",
                "--name",
                name,
                "--restart",
                "no",
                *[
                    part
                    for key, value in labels.items()
                    for part in ("--label", key + "=" + value)
                ],
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                *arguments,
            )
            .decode()
            .strip()
        )
        execute("start", identifier)
        return identifier

    def finished(identifier: str, log_name: str) -> None:
        code = execute("wait", identifier, observe=True).strip()
        logs = subprocess.run(
            [*base, "logs", identifier], capture_output=True, timeout=30
        )
        save(log_name, logs.stdout + logs.stderr)
        if code != b"0":
            raise ValueError("BSS_KAFKA_SANDBOX_CHECK_FAILED")

    metadata = inspect("image", image)
    if metadata is None or metadata["Id"] != image or inspect("image", KAFKA) is None:
        raise ValueError("BSS_KAFKA_SANDBOX_IMAGES_REQUIRED")
    daemon = json.loads(execute("info", "--format", "{{json .}}"))["ID"]
    save(
        "scope.json",
        json.dumps({"scope": scope, "run": run, "daemon": daemon}).encode(),
    )
    try:
        identifiers = execute("network", "ls", "-q").decode().splitlines()
        records = cast(
            list[dict[str, Any]],
            json.loads(execute("network", "inspect", *identifiers)),
        )
        used: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for row in records:
            ipam = cast(dict[str, Any], row.get("IPAM") or {})
            configs = cast(list[dict[str, Any]], ipam.get("Config") or [])
            used.extend(
                ipaddress.ip_network(str(config["Subnet"]), strict=False)
                for config in configs
                if config.get("Subnet")
            )
        subnet = next(
            part
            for part in ipaddress.ip_network("10.254.0.0/16").subnets(new_prefix=24)
            if not any(part.overlaps(previous) for previous in used)
        )
        network = scope + "-network"
        execute(
            "network",
            "create",
            "--internal",
            "--subnet",
            str(subnet),
            *[
                part
                for key, value in labels.items()
                for part in ("--label", key + "=" + value)
            ],
            network,
        )
        configuration = {
            "CLUSTER_ID": base64.urlsafe_b64encode(uuid.uuid4().bytes)
            .decode()
            .rstrip("="),
            "KAFKA_NODE_ID": "1",
            "KAFKA_PROCESS_ROLES": "broker,controller",
            "KAFKA_LISTENERS": "PLAINTEXT://:9092,CONTROLLER://:9093",
            "KAFKA_ADVERTISED_LISTENERS": "PLAINTEXT://broker:9092",
            "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
            "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": (
                "PLAINTEXT:PLAINTEXT,CONTROLLER:PLAINTEXT"
            ),
            "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@broker:9093",
            "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
            "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
            "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
            "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
            "KAFKA_LOG_DIRS": "/var/lib/kafka/data/logs",
            "KAFKA_LOG_SEGMENT_BYTES": "16777216",
            "KAFKA_METADATA_LOG_SEGMENT_BYTES": "16777216",
            "KAFKA_NUM_NETWORK_THREADS": "2",
            "KAFKA_NUM_IO_THREADS": "2",
            "KAFKA_HEAP_OPTS": "-Xms128m -Xmx384m",
        }
        broker = create(
            scope + "-broker",
            [
                "--network",
                network,
                "--network-alias",
                "broker",
                "--memory",
                "768m",
                "--cpus",
                "1",
                *[
                    part
                    for target, size in (
                        ("/etc/kafka/secrets", "1m"),
                        ("/mnt/shared/config", "8m"),
                        ("/var/lib/kafka/data", "160m"),
                    )
                    for part in ("--tmpfs", target + ":size=" + size + ",mode=1777")
                ],
                *[
                    part
                    for key, value in configuration.items()
                    for part in ("--env", key + "=" + value)
                ],
                KAFKA,
            ],
        )
        readiness = (
            "import time; from confluent_kafka.admin import AdminClient; "
            "client=AdminClient({'bootstrap.servers':'broker:9092'}); "
            "deadline=time.monotonic()+90\n"
            "while time.monotonic()<deadline:\n"
            " try:\n"
            "  assert client.list_topics(timeout=5).brokers; print('READY'); break\n"
            " except Exception: time.sleep(1)\n"
            "else: raise RuntimeError('BSS_KAFKA_SANDBOX_NOT_READY')\n"
        )
        ready = create(
            scope + "-readiness",
            [
                "--network",
                network,
                "--memory",
                "256m",
                "--cpus",
                "1",
                image,
                "python",
                "-c",
                readiness,
            ],
        )
        finished(ready, "readiness.log")
        client = create(
            scope + "-tests",
            [
                "--network",
                network,
                "--memory",
                "1536m",
                "--cpus",
                "1",
                "--env",
                "AELEV_TEST_KAFKA_BOOTSTRAP=broker:9092",
                image,
                "python",
                "-m",
                "pytest",
                "test/test_kafka_roundtrip.py",
            ],
        )
        finished(client, "pytest.log")
        broker_state = inspect("container", broker)
        if broker_state is None or broker_state["State"]["OOMKilled"]:
            raise ValueError("BSS_KAFKA_SANDBOX_BROKER_FAILED")
        result = {
            "code": "BSS_DELTA_SQL_RETRY_KAFKA_PASSED",
            "scope": scope,
            "daemon": daemon,
            "image": image,
            "kafka": KAFKA,
            "real_kafka": True,
            "sql_fault_injected": True,
            "real_postgresql": False,
            "working_state_accessed": False,
            "model_started": False,
            "cleanup_complete": False,
        }
    finally:
        for name in reversed(names):
            row = inspect("container", name)
            if row is not None:
                if row["Name"] != "/" + name or any(
                    row["Config"]["Labels"].get(k) != v for k, v in labels.items()
                ):
                    raise ValueError("BSS_KAFKA_SANDBOX_CLEANUP_SCOPE_CHANGED")
                logs = subprocess.run(
                    [*base, "logs", row["Id"]], capture_output=True, timeout=30
                )
                save(name + ".log", logs.stdout + logs.stderr)
                execute("rm", "--force", row["Id"])
        if network is not None:
            row = inspect("network", network)
            if row is not None:
                if row.get("Labels") != labels:
                    raise ValueError("BSS_KAFKA_SANDBOX_CLEANUP_SCOPE_CHANGED")
                execute("network", "rm", row["Id"])
    result["cleanup_complete"] = True
    save("result.json", json.dumps(result, sort_keys=True).encode())
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.root, args.endpoint, args.image), sort_keys=True))


if __name__ == "__main__":
    main()
