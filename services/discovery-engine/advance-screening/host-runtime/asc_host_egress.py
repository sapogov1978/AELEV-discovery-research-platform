"""Run the existing approved renewal and deliver only its owner's public output."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_recovery import RecoveryOperator, require


def object_value(value: Any) -> dict[str, Any]:
    require(type(value) is dict, "ASC_INSTALL_EGRESS_OBJECT_REQUIRED")
    return cast(dict[str, Any], value)


def read(path: Path, limit: int) -> bytes:
    require(
        not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)),
        "ASC_INSTALL_EGRESS_SOURCE_UNSAFE",
    )
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_nlink == 1
            and before.st_size <= limit,
            "ASC_INSTALL_EGRESS_SOURCE_UNSAFE",
        )
        if os.name != "nt":
            require(
                before.st_uid == os.getuid() and not before.st_mode & 0o022,
                "ASC_INSTALL_EGRESS_SOURCE_UNSAFE",
            )
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        current = path.stat(follow_symlinks=False)

    def identity(value: os.stat_result) -> tuple[int, ...]:
        return (
            value.st_dev,
            value.st_ino,
            value.st_size,
            value.st_mode,
            value.st_uid,
            value.st_gid,
            value.st_nlink,
            value.st_mtime_ns,
            value.st_ctime_ns,
        )

    require(
        len(raw) <= limit and identity(before) == identity(after) == identity(current),
        "ASC_INSTALL_EGRESS_SOURCE_CHANGED",
    )
    return raw


def validate(
    value: dict[str, Any], client: RecoveryOperator, *, verify_modules: bool = True
) -> None:
    fields = {
        "owner",
        "schema_version",
        "installation_id",
        "project",
        "daemon_id",
        "image_id",
        "identity",
        "ca_sha256",
        "provider_python",
        "provider_directory",
        "provider_modules",
        "provider_state",
        "client_directory",
        "status_directory",
    }
    require(
        set(value) == fields
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("project") == client.project
        and value.get("daemon_id") == client.daemon
        and isinstance(value.get("identity"), str)
        and value["identity"].startswith("spiffe://")
        and re.fullmatch(r"[a-f0-9]{64}", value.get("ca_sha256", "")) is not None
        and re.fullmatch(r"sha256:[a-f0-9]{64}", value.get("image_id", "")) is not None
        and str(uuid.UUID(value["installation_id"])) == value["installation_id"],
        "ASC_INSTALL_EGRESS_PLAN_INVALID",
    )
    for name in (
        "provider_python",
        "provider_directory",
        "provider_state",
        "client_directory",
        "status_directory",
    ):
        require(
            isinstance(value[name], str)
            and Path(value[name]).is_absolute()
            and not any(c in value[name] for c in "\r\n\x00"),
            "ASC_INSTALL_EGRESS_PLAN_INVALID",
        )
    modules = object_value(value["provider_modules"])
    require(
        set(modules) == {"renewal.py", "provision.py", "authorization.py"},
        "ASC_INSTALL_EGRESS_PROVIDER_CHANGED",
    )
    for name, expected in modules.items():
        require(
            isinstance(expected, str)
            and re.fullmatch(r"[a-f0-9]{64}", expected) is not None
            and (
                not verify_modules
                or hashlib.sha256(
                    read(Path(value["provider_directory"]) / name, 262144)
                ).hexdigest()
                == expected
            ),
            "ASC_INSTALL_EGRESS_PROVIDER_CHANGED",
        )


def report(path: Path, started: float, successful: bool) -> dict[str, Any]:
    try:
        value = object_value(json.loads(read(path, 8192)))
        require(
            type(value.get("schema_version")) is int and value["schema_version"] == 1,
            "ASC_INSTALL_EGRESS_REPORT_INVALID",
        )
        checked = value.get("checked_at")
        require(
            isinstance(checked, int | float)
            and not isinstance(checked, bool)
            and math.isfinite(checked)
            and started <= checked <= time.time(),
            "ASC_INSTALL_EGRESS_REPORT_INVALID",
        )
        if successful or value.get("healthy") is False:
            return dict(value)
    except (OSError, ValueError, TypeError):
        pass
    return {
        "schema_version": 1,
        "healthy": False,
        "code": "RENEWAL_EXECUTION_UNCONFIRMED",
        "stage": "DELIVERY",
        "checked_at": time.time(),
        "last_failure_at": time.time(),
        "last_failure_code": "RENEWAL_EXECUTION_UNCONFIRMED",
    }


def target(value: dict[str, Any], client: RecoveryOperator) -> dict[str, Any]:
    """Verify only the owned delivery destination, never execute a renewal."""
    require(
        client.command("info", "--format", "{{.ID}}").decode().strip() == client.daemon,
        "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
    )
    image: dict[str, Any] = json.loads(
        client.command("image", "inspect", value["image_id"], "--format", "{{json .}}")
    )
    require(
        image.get("Id") == value["image_id"]
        and image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.egress-delivery")
        == "1",
        "ASC_INSTALL_EGRESS_DELIVERY_PROTOCOL_MISMATCH",
    )
    owner = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.project": client.project,
        "io.aelev.installation": value["installation_id"],
    }
    original_volumes: dict[str, Any] = {}
    for role in ("egress", "egress-status"):
        volume: dict[str, Any] = json.loads(
            client.command(
                "volume",
                "inspect",
                client.project + "_" + role,
                "--format",
                "{{json .}}",
            )
        )
        require(
            volume.get("Driver") == "local"
            and volume.get("Scope") == "local"
            and volume.get("Options") in (None, {})
            and volume.get("Labels") == {**owner, "io.aelev.role": role},
            "ASC_INSTALL_EGRESS_VOLUME_SCOPE_INVALID",
        )
        original_volumes[role] = volume
    return original_volumes


def renew(value: dict[str, Any], client: RecoveryOperator) -> bytes:
    """Run the preserved operator without any Docker dependency or forced retry."""
    validate(value, client)
    source = Path(value["client_directory"])
    ca = read(source / "ca.crt", 65536)
    require(
        hashlib.sha256(ca).hexdigest() == value["ca_sha256"],
        "ASC_INSTALL_EGRESS_TRUST_CHANGED",
    )
    started = time.time()
    # No outer timeout may kill the provider halfway through its durable audit.
    result = subprocess.run(
        [
            value["provider_python"],
            str(Path(value["provider_directory"]) / "renewal.py"),
            "once",
            "--state-directory",
            value["provider_state"],
        ],
        capture_output=True,
        check=False,
        env=artifacts.child_environment(),
    )
    public = report(
        Path(value["status_directory"]) / "status.json", started, result.returncode == 0
    )
    certificate = None
    if public.get("healthy") is True:
        certificate = base64.b64encode(read(source / "client.crt", 65536)).decode()
    server = None
    server_path = Path(value["status_directory"]) / "server-status.json"
    if server_path.is_file():
        try:
            candidate: dict[str, Any] = json.loads(read(server_path, 8192))
            checked = candidate.get("checked_at")
            if (
                isinstance(checked, int | float)
                and not isinstance(checked, bool)
                and math.isfinite(checked)
                and 0 <= time.time() - checked <= 120
            ):
                server = candidate
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    payload = json.dumps(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": value["installation_id"],
            "identity": value["identity"],
            "ca_sha256": value["ca_sha256"],
            "certificate_base64": certificate,
            "client_status": public,
            "server_status": server,
        },
        sort_keys=True,
    ).encode()
    require(len(payload) <= 131072, "ASC_INSTALL_EGRESS_DELIVERY_TOO_LARGE")
    require(read(source / "ca.crt", 65536) == ca, "ASC_INSTALL_EGRESS_TRUST_CHANGED")
    validate(value, client)
    return payload


def deliver(
    value: dict[str, Any],
    client: RecoveryOperator,
    payload: bytes,
    *,
    expected: dict[str, Any] | None = None,
    name: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Deliver a verified result; never call or retry the mutating operator."""
    require(len(payload) <= 131072, "ASC_INSTALL_EGRESS_DELIVERY_TOO_LARGE")
    packet = object_value(json.loads(payload))
    require(
        set(packet)
        == {
            "owner",
            "schema_version",
            "installation_id",
            "identity",
            "ca_sha256",
            "certificate_base64",
            "client_status",
            "server_status",
        }
        and packet.get("owner") == "advance-screening"
        and type(packet.get("schema_version")) is int
        and packet["schema_version"] == 1
        and all(
            packet.get(key) == value.get(key)
            for key in ("installation_id", "identity", "ca_sha256")
        )
        and isinstance(packet.get("client_status"), dict)
        and type(packet["client_status"].get("healthy")) is bool
        and (
            packet["client_status"]["healthy"]
            or packet.get("certificate_base64") is None
        ),
        "ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID",
    )
    positive = packet["client_status"]["healthy"]
    # A negative report must remain deliverable after loss/change of the old
    # operator or source trust. It never includes a leaf or grants authority.
    validate(value, client, verify_modules=positive)
    if positive:
        require(
            hashlib.sha256(
                read(Path(value["client_directory"]) / "ca.crt", 65536)
            ).hexdigest()
            == value["ca_sha256"],
            "ASC_INSTALL_EGRESS_TRUST_CHANGED",
        )
    volumes = target(value, client)
    require(
        expected is None or volumes == expected, "ASC_INSTALL_EGRESS_VOLUME_CHANGED"
    )
    owner = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.project": client.project,
        "io.aelev.installation": value["installation_id"],
    }
    args = [
        client.docker,
        "--host",
        client.endpoint,
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--memory",
        "128m",
        "--pids-limit",
        "32",
        "--no-healthcheck",
        "--tmpfs",
        "/tmp:size=8m,mode=1777",
    ]
    for key, item in sorted({**owner, "io.aelev.role": "egress-delivery"}.items()):
        args += ["--label", key + "=" + item]
    if name is not None:
        require(
            name
            == client.project
            + "-asc-egress-delivery-"
            + value["installation_id"].replace("-", ""),
            "ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID",
        )
        args += [
            "--name",
            name,
            "--label",
            "io.aelev.egress.operation=" + hashlib.sha256(payload).hexdigest(),
        ]
    for role in ("egress", "egress-status"):
        args += [
            "--mount",
            "type=volume,source="
            + client.project
            + "_"
            + role
            + ",target=/var/lib/aelev-"
            + role,
        ]
    args += [
        "--entrypoint",
        "python",
        value["image_id"],
        "-m",
        "advance_screening.installation_egress_delivery",
    ]
    answer = object_value(json.loads(client.runner(args, payload, timeout)))
    require(
        answer.get("owner") == "advance-screening"
        and answer.get("installation_id") == value["installation_id"]
        and answer.get("code") == "ASC_INSTALL_EGRESS_DELIVERY_VERIFIED"
        and answer.get("rights_changed") is False
        and answer.get("queue_resumed") is False,
        "ASC_INSTALL_EGRESS_DELIVERY_UNCONFIRMED",
    )
    return dict(answer)


def once(value: dict[str, Any], client: RecoveryOperator) -> dict[str, Any]:
    """Preserve the original diagnostic entry; scheduled maintenance uses cycle."""
    validate(value, client)
    original = target(value, client)
    return deliver(value, client, renew(value, client), expected=original)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    try:
        artifacts.check_private(args.request)
        value = json.loads(read(args.request, 65536))
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=value["daemon_id"],
            project=value["project"],
            cache=args.cache,
        )
        artifacts.check_private(args.cache, directory=True)
        with artifacts.instance_lock(args.cache, "control-installation.lock"):
            result = once(value, client)
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        code = str(error)
        if re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code) is None:
            code = "ASC_INSTALL_EGRESS_DELIVERY_UNCONFIRMED"
        sys.stderr.write(json.dumps({"code": code}) + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
