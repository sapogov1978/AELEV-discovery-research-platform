"""Fixed preparation helper for one validated own Docker volume at a time."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import stat
import sys
import uuid
from pathlib import Path
from typing import Any, cast

from .installation_files import atomic
from .installation_journal import load, reason
from .json_codec import encode

LIMIT = 2 * 1024 * 1024
BOOTSTRAP_ROLES = {"spire-control-bootstrap", "spire-compute-bootstrap"}
PUBLIC = {
    "ui-nginx",
    "ui-public",
    "observation-configuration",
    "egress-status",
    "sql-renewal-status",
    "telemetry-renewal-status",
    "publisher-renewal-status",
    "model-release",
    "spire-control-request",
    "spire-compute-request",
    "spire-control-plan",
    "spire-compute-plan",
    "native-plan",
}
FILES = {
    "spire-control-bootstrap": {
        "plan.json",
        "bundle.crt",
        "join-token",
        "receipt.json",
    },
    "spire-compute-bootstrap": {
        "plan.json",
        "bundle.crt",
        "join-token",
        "receipt.json",
    },
    "spire-control-request": {"request.json"},
    "spire-compute-request": {"request.json"},
    "spire-control-plan": {"plan.json"},
    "spire-compute-plan": {"plan.json"},
    "native-plan": {"native-plan.json"},
    "database": {"url", "password", "ca.crt", "client.crt", "client.key"},
    "identity": {"ca.crt"},
    "status": {
        "publisher.crt",
        "publisher.key",
        "shell-ca.crt",
        "identity-ca.crt",
        "client-secret",
    },
    "identity-admin": {"admin-user", "admin-password"},
    "kafka": {"ca.crt", "client.crt", "client.key"},
    "kafka-admin": {"ca.crt", "client.crt", "client.key"},
    "egress": {"ca.crt", "client.crt", "client.key", "grant.json"},
    "egress-status": {"status.json", "server-status.json"},
    "sql-renewal-status": {"status.json"},
    "telemetry-renewal-status": {"status.json"},
    "publisher-renewal-status": {"status.json"},
    "grafana": {"grafana-ca.crt", "token"},
    "frontend-tls": {"ui.crt", "ui.key", "api.crt", "api.key"},
    "model-release": {"qwen-review.json"},
    "ui-nginx": {"default.conf"},
    "ui-public": {"runtime-config.json"},
    "observation-configuration": {
        "sender.local.json",
        "prometheus.yml",
        "rules.yml",
        "dashboard.json",
    },
    "telemetry-client": {"runtime.crt", "runtime.key", "sender-ca.crt"},
    "telemetry-sender": {
        "sender.crt",
        "sender.key",
        "sender-ca.crt",
        "local-write-ca.crt",
        "local-write.crt",
        "local-write.key",
        "local-query-ca.crt",
        "local-query.crt",
        "local-query.key",
        "health-ca.crt",
        "central-ca.crt",
        "central-write.crt",
        "central-write.key",
    },
}
INITIALIZABLE = set(FILES) | {
    "qwen-client",
    "compute-state",
    "status-data",
    "telemetry-data",
    "database-backup",
    "database-restore",
    "state-backup",
    "sso-state",
}


def root_directory(root: Path) -> None:
    if (
        any(path.is_symlink() for path in (root, *root.parents))
        or not root.is_dir()
        or root.resolve() in {Path("/"), Path.home().resolve(), Path.cwd().resolve()}
    ):
        raise ValueError("ASC_INSTALL_MATERIAL_ROOT_INVALID")


def initialize(root: Path, role: str, *, uid: int = 10001, gid: int = 10001) -> None:
    """Only initialize an empty volume, never recursively chown existing data."""
    root_directory(root)
    if role not in INITIALIZABLE:
        raise ValueError("ASC_INSTALL_MATERIAL_ROLE_INVALID")
    if role in BOOTSTRAP_ROLES:
        # Only the privileged one-shot provider installer consumes these inputs.
        # Neither the runtime UID nor a status reader may read the initial token.
        uid = gid = 0
    info = root.stat()
    mode = 0o755 if role in PUBLIC else 0o750 if role == "frontend-tls" else 0o700
    if info.st_uid == uid and info.st_gid == gid and stat.S_IMODE(info.st_mode) == mode:
        return
    if info.st_uid not in {0, uid} or any(root.iterdir()):
        raise ValueError("ASC_INSTALL_NONEMPTY_VOLUME_PRESERVED")
    os.chmod(root, mode)
    os.chown(root, uid, gid)


def existing(path: Path, mode: int | None = None, *, limit: int = 256 * 1024) -> bytes:
    if not 0 < limit <= LIMIT:
        raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_gid != os.getgid()
            or info.st_nlink != 1
        ):
            raise ValueError("ASC_INSTALL_MATERIAL_FILE_INVALID")
        if mode is not None and stat.S_IMODE(info.st_mode) != mode:
            raise ValueError("ASC_INSTALL_MATERIAL_PERMISSIONS_CHANGED")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
    return raw


def verified_files(root: Path, role: str, installation_id: str) -> dict[str, bytes]:
    """Read one complete sealed input through the canonical material verifier."""
    root_directory(root)
    raw_marker = load(root / ".asc-material.json", 32768)
    if not isinstance(raw_marker, dict):
        raise ValueError("ASC_INSTALL_MATERIAL_NOT_READY")
    marker = cast(dict[str, Any], raw_marker)
    if (
        marker.get("owner") != "advance-screening"
        or type(marker.get("schema_version")) is not int
        or marker.get("schema_version") != 1
        or marker.get("installation_id") != installation_id
        or marker.get("role") != role
        or role not in FILES
        or not isinstance(marker.get("files"), dict)
        or set(marker["files"]) != FILES[role]
        or marker.get("pending") != {}
    ):
        raise ValueError("ASC_INSTALL_MATERIAL_NOT_READY")
    mode = 0o644 if role in PUBLIC else 0o640 if role == "frontend-tls" else 0o600
    content = {name: existing(root / name, mode) for name in FILES[role]}
    seed(
        root,
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation_id,
            "role": role,
            "files": {
                name: base64.b64encode(raw).decode("ascii")
                for name, raw in content.items()
            },
        },
        verify_only=True,
    )
    return content


def seed(
    root: Path,
    document: dict[str, Any],
    *,
    replace: bool = False,
    verify_only: bool = False,
    refresh_status: bool = False,
) -> None:
    """Validate every byte before writing; a changed managed file is not adopted."""
    root_directory(root)
    if root.stat().st_uid != os.getuid():
        raise ValueError("ASC_INSTALL_MATERIAL_USER_MISMATCH")
    if (
        set(document) != {"owner", "schema_version", "installation_id", "role", "files"}
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or document["role"] not in FILES
    ):
        raise ValueError("ASC_INSTALL_MATERIAL_SCOPE_INVALID")
    installation = document["installation_id"]
    if (
        not isinstance(installation, str)
        or str(uuid.UUID(installation)) != installation
        or uuid.UUID(installation).int == 0
    ):
        raise ValueError("ASC_INSTALL_UUID_INVALID")
    role = document["role"]
    if refresh_status and (
        role
        not in {
            "sql-renewal-status",
            "telemetry-renewal-status",
            "publisher-renewal-status",
        }
        or not replace
        or verify_only
    ):
        raise ValueError("ASC_INSTALL_MATERIAL_SCOPE_INVALID")
    files = document["files"]
    if not isinstance(files, dict):
        raise ValueError("ASC_INSTALL_MATERIAL_FILES_INVALID")
    files = cast(dict[str, Any], files)
    if not 0 < len(files) <= 32:
        raise ValueError("ASC_INSTALL_MATERIAL_FILES_INVALID")
    content: dict[str, bytes] = {}
    total = 0
    for name, value in files.items():
        if name not in FILES[role] or not isinstance(value, str) or len(value) > LIMIT:
            raise ValueError("ASC_INSTALL_MATERIAL_FILES_INVALID")
        raw = base64.b64decode(value, validate=True)
        total += len(raw)
        if not 0 < len(raw) <= 256 * 1024 or total > LIMIT:
            raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
        content[name] = raw
    marker = root / ".asc-material.json"
    binding = {
        key: document[key]
        for key in ("owner", "schema_version", "installation_id", "role")
    }
    previous: dict[str, Any] = {}
    if marker.exists():
        existing(marker, 0o600)
        document_value = load(marker, 32768)
        if not isinstance(document_value, dict):
            raise ValueError("ASC_INSTALL_MATERIAL_OWNER_MISMATCH")
        previous = cast(dict[str, Any], document_value)
        if (
            set(previous) != {*binding, "files", "pending"}
            or {key: previous.get(key) for key in binding} != binding
            or type(previous.get("schema_version")) is not int
        ):
            raise ValueError("ASC_INSTALL_MATERIAL_OWNER_MISMATCH")
    elif any(root.iterdir()):
        raise ValueError("ASC_INSTALL_UNKNOWN_MATERIAL_PRESERVED")
    for key in ("files", "pending"):
        values = previous.get(key, {})
        if not isinstance(values, dict):
            raise ValueError("ASC_INSTALL_MATERIAL_MANIFEST_INVALID")
        if any(
            name not in FILES[role]
            or not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            for name, digest in cast(dict[str, Any], values).items()
        ):
            raise ValueError("ASC_INSTALL_MATERIAL_MANIFEST_INVALID")
    previous_files = cast(dict[str, str], previous.get("files", {}))
    wanted = {name: hashlib.sha256(raw).hexdigest() for name, raw in content.items()}
    if previous.get("pending") and previous["pending"] != wanted:
        if not refresh_status or set(content) != {"status.json"}:
            raise ValueError("ASC_INSTALL_MATERIAL_OPERATION_CHANGED")
        # A fresh authoritative health projection supersedes an interrupted
        # older report, never credentials or a completed changed material set.
        if any(
            path.name not in {marker.name, "status.json"} for path in root.iterdir()
        ):
            raise ValueError("ASC_INSTALL_UNKNOWN_MATERIAL_PRESERVED")
        path = root / "status.json"
        current: dict[str, str] = {}
        if path.exists() or path.is_symlink():
            digest = hashlib.sha256(existing(path, 0o644)).hexdigest()
            if digest not in {
                previous_files.get("status.json"),
                previous["pending"].get("status.json"),
            }:
                raise ValueError("ASC_INSTALL_MANAGED_MATERIAL_CHANGED")
            current["status.json"] = digest
        elif previous_files:
            raise ValueError("ASC_INSTALL_MANAGED_MATERIAL_CHANGED")
        previous = {**previous, "files": current, "pending": {}}
        atomic(marker, encode(previous))
        previous_files = current
    managed: dict[str, str] = dict(previous_files)
    mode = 0o644 if role in PUBLIC else 0o640 if role == "frontend-tls" else 0o600
    if any(
        path.name not in {*managed, *content, marker.name} for path in root.iterdir()
    ):
        raise ValueError("ASC_INSTALL_UNKNOWN_MATERIAL_PRESERVED")
    # Check all old managed files first: partial writes are resumable only when
    # the existing bytes match either the old manifest or this exact new input.
    for name, old_digest in managed.items():
        path = root / name
        if name not in FILES[role] or path.is_symlink() or not path.is_file():
            raise ValueError("ASC_INSTALL_MANAGED_MATERIAL_CHANGED")
        raw = existing(path, mode)
        if hashlib.sha256(raw).hexdigest() != old_digest and content.get(name) != raw:
            raise ValueError("ASC_INSTALL_MANAGED_MATERIAL_CHANGED")
    for name, raw in content.items():
        path = root / name
        if path.is_symlink():
            raise ValueError("ASC_INSTALL_MATERIAL_SYMLINK")
        if (
            path.exists()
            and existing(path, mode) != raw
            and (not replace or name not in managed)
        ):
            raise ValueError("ASC_INSTALL_EXISTING_MATERIAL_PRESERVED")
    if verify_only:
        if (
            not previous
            or previous.get("pending")
            or any(
                not (root / name).is_file()
                or existing(root / name, mode) != raw
                or managed.get(name) != hashlib.sha256(raw).hexdigest()
                for name, raw in content.items()
            )
        ):
            raise ValueError("ASC_INSTALL_MATERIAL_NOT_READY")
        return
    # A first reservation is durable before the first secret file. This also
    # permits replay after a crash midway through the initial bundle.
    if (
        previous
        and not previous.get("pending")
        and all(managed.get(name) == digest for name, digest in wanted.items())
    ):
        return
    atomic(marker, encode({**binding, "files": managed, "pending": wanted}))
    for name, raw in content.items():
        path = root / name
        if not path.exists() or existing(path) != raw:
            atomic(path, raw, mode)
        managed[name] = hashlib.sha256(raw).hexdigest()
    atomic(marker, encode({**binding, "files": managed, "pending": {}}))


def snapshot_observation(root: Path, installation: str) -> dict[str, Any]:
    """Export only sealed generated observation files, never credentials."""
    root_directory(root)
    if (
        root.stat().st_uid != os.getuid()
        or str(uuid.UUID(installation)) != installation
        or uuid.UUID(installation).int == 0
    ):
        raise ValueError("ASC_INSTALL_MATERIAL_SCOPE_INVALID")
    files = (
        verified_files(root, "observation-configuration", installation)
        if any(root.iterdir())
        else {}
    )
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "role": "observation-configuration",
        "files": {name: base64.b64encode(raw).decode() for name, raw in files.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("initialize", "seed", "verify", "snapshot-observation")
    )
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--role", choices=sorted(INITIALIZABLE))
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--installation-id")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if re.fullmatch(r"/var/lib/aelev-[A-Za-z0-9_-]+", str(arguments.root)) is None:
            raise ValueError("ASC_INSTALL_MATERIAL_ROOT_INVALID")
        if arguments.action == "snapshot-observation":
            if (
                arguments.role is not None
                or arguments.replace
                or arguments.installation_id is None
            ):
                raise ValueError("ASC_INSTALL_MATERIAL_SCOPE_INVALID")
            sys.stdout.buffer.write(
                encode(snapshot_observation(arguments.root, arguments.installation_id))
            )
            return
        if arguments.installation_id is not None:
            raise ValueError("ASC_INSTALL_MATERIAL_SCOPE_INVALID")
        if arguments.action == "initialize":
            initialize(arguments.root, arguments.role)
        else:
            raw = sys.stdin.buffer.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
            seed(
                arguments.root,
                json.loads(raw),
                replace=arguments.replace,
                verify_only=arguments.action == "verify",
            )
        if arguments.action == "verify":
            sys.stdout.buffer.write(
                encode({"ready": True, "code": "ASC_INSTALL_MATERIAL_READY"})
            )
        logging.getLogger(__name__).info(
            json.dumps({"code": "ASC_INSTALL_MATERIAL_READY"})
        )
    except (OSError, ValueError, TypeError, KeyError) as error:
        if arguments.action == "verify":
            sys.stdout.buffer.write(encode({"ready": False, "code": reason(error)}))
            return
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
