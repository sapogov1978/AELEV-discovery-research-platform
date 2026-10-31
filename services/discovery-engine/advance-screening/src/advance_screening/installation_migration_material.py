"""Copy fixed own runtime credentials without exposing bytes in operator output."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import stat
import sys
import uuid
from pathlib import Path
from typing import Any, cast

from .installation_docker import Docker
from .installation_journal import reason
from .installation_material import FILES, LIMIT
from .json_codec import encode

SOURCES = {
    "database": "/run/secrets/database",
    "identity": "/run/secrets/identity",
    "status": "/run/secrets/status",
    "kafka": "/run/secrets/kafka",
    "egress": "/run/secrets/egress",
    "telemetry-client": "/run/secrets/telemetry/client",
    "telemetry-sender": "/run/secrets/telemetry/sender",
}
REQUIRED = {role: FILES[role] for role in SOURCES} | {
    "database": {"url", "ca.crt", "client.crt", "client.key"},
    "egress": {"ca.crt", "client.crt", "client.key"},
}
TARGET = "/var/lib/aelev-material"
HELPER = "advance_screening.installation_material"


def read_file(path: Path) -> bytes:
    """Bounded regular-file read; fail on links, public secrets or concurrent edits."""
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("ASC_INSTALL_MIGRATION_SYMLINK")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_mode & 0o022
            or path.name in {"url", "password", "client-secret"}
            and before.st_mode & 0o007
            or path.suffix == ".key"
            and before.st_mode & 0o007
            or before.st_size > 256 * 1024
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_FILE_UNSAFE")
        raw = stream.read(256 * 1024 + 1)

        def identity(info: os.stat_result) -> tuple[int, ...]:
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        if identity(os.fstat(stream.fileno())) != identity(before) or identity(
            path.stat(follow_symlinks=False)
        ) != identity(before):
            raise ValueError("ASC_INSTALL_MIGRATION_FILE_CHANGED")
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("ASC_INSTALL_MIGRATION_FILE_SIZE_INVALID")
    return raw


def export(root: Path, role: str, installation_id: str) -> bytes:
    """Return private material only to the capturing operator process, never logs."""
    if (
        role not in SOURCES
        or str(uuid.UUID(installation_id)) != installation_id
        or not uuid.UUID(installation_id).int
    ):
        raise ValueError("ASC_INSTALL_MIGRATION_SCOPE_INVALID")
    content: dict[str, bytes] = {}
    for name in sorted(FILES[role]):
        path = root / name
        if path.exists() or path.is_symlink():
            content[name] = read_file(path)
        elif name in REQUIRED[role]:
            raise ValueError("ASC_INSTALL_MIGRATION_REQUIRED_FILE_MISSING")
    if sum(map(len, content.values())) > LIMIT:
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_TOO_LARGE")
    # A rotation between reads must never produce an acknowledged mixed bundle.
    for name, raw in content.items():
        if read_file(root / name) != raw:
            raise ValueError("ASC_INSTALL_MIGRATION_FILE_CHANGED")
    if any((root / name).exists() for name in FILES[role] - content.keys()):
        raise ValueError("ASC_INSTALL_MIGRATION_FILE_CHANGED")
    result = encode(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation_id,
            "role": role,
            "files": {
                name: base64.b64encode(raw).decode() for name, raw in content.items()
            },
        }
    )
    if len(result) > LIMIT:
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_TOO_LARGE")
    return result


def transfer(
    docker: Docker,
    snapshot: dict[str, Any],
    *,
    image_id: str,
    role: str,
    refresh_tls: bool = False,
    tls_issuers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Copy own material; only unused staging may receive verified renewed leaves."""
    if tls_issuers is not None:
        from .installation_tls_staging import issuer_candidates

        tls_issuers = issuer_candidates(tls_issuers, role)
        if tls_issuers and not refresh_tls:
            raise ValueError("ASC_INSTALL_TLS_STAGING_HELPER_REQUIRED")
    raw = docker.read_material(snapshot, image_id=image_id, role=role)
    if len(raw) > LIMIT:
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_TOO_LARGE")
    parsed: Any = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_INVALID")
    document = cast(dict[str, Any], parsed)
    if (
        set(document) != {"owner", "schema_version", "installation_id", "role", "files"}
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or document["installation_id"] != docker.installation_id
        or document["role"] != role
    ):
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_INVALID")
    raw_files: Any = document["files"]
    if not isinstance(raw_files, dict):
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_INVALID")
    files = cast(dict[str, Any], raw_files)
    if not REQUIRED[role] <= files.keys() <= FILES[role] or any(
        not isinstance(value, str) for value in files.values()
    ):
        raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_INVALID")
    for value in files.values():
        decoded = base64.b64decode(value, validate=True)
        if not 0 < len(decoded) <= 256 * 1024:
            raise ValueError("ASC_INSTALL_MIGRATION_BUNDLE_INVALID")
    volume = docker.volume(role)
    docker.task(
        image_id=image_id,
        module=HELPER,
        arguments=("initialize", "--root", TARGET, "--role", role),
        volumes=((volume, role, TARGET, False),),
        initialize_root=True,
    )
    if refresh_tls:
        from .installation_tls_staging import CODE, PAIRS

        if role in PAIRS:
            live = False
            for identifier in docker.volume_consumers(volume):
                consumer = docker.inspect("container", identifier)
                if consumer is None:
                    raise ValueError("ASC_INSTALL_TLS_STAGING_CONSUMERS_CHANGED")
                if consumer.get("State", {}).get("Running") is not False:
                    live = True
            if not live:
                answer = docker.task(
                    image_id=image_id,
                    module="advance_screening.installation_tls_staging",
                    arguments=(
                        "--installation-id",
                        docker.installation_id,
                        "--role",
                        role,
                    ),
                    payload=(
                        encode({**document, "issuer_certificates": tls_issuers})
                        if tls_issuers
                        else raw
                    ),
                    volumes=((volume, role, TARGET, False),),
                )
                if json.loads(answer) != {"ready": True, "code": CODE}:
                    raise ValueError("ASC_INSTALL_TLS_STAGING_NOT_VERIFIED")
            # A live consumer permits only the existing non-replacing seed:
            # exact bytes remain repeatable, a renewed leaf stays fail closed.
    for action in ("seed", "verify"):
        if role == "egress" and action == "seed":
            answer = docker.task(
                image_id=image_id,
                module="advance_screening.installation_egress_staging",
                arguments=("--installation-id", docker.installation_id),
                payload=raw,
                volumes=((volume, role, TARGET, False),),
            )
            if json.loads(answer) != {
                "ready": True,
                "code": "ASC_INSTALL_EGRESS_STAGING_VERIFIED",
            }:
                raise ValueError("ASC_INSTALL_EGRESS_STAGING_NOT_VERIFIED")
        answer = docker.task(
            image_id=image_id,
            module=HELPER,
            arguments=(action, "--root", TARGET),
            payload=raw,
            volumes=((volume, role, TARGET, action == "verify"),),
        )
        if action == "verify" and json.loads(answer) != {
            "ready": True,
            "code": "ASC_INSTALL_MATERIAL_READY",
        }:
            raise ValueError("ASC_INSTALL_MIGRATION_VERIFY_FAILED")
    return {
        "code": "ASC_INSTALL_MIGRATION_MATERIAL_VERIFIED",
        "role": role,
        "volume": volume,
        "files": len(files),
        "bundle_sha256": hashlib.sha256(raw).hexdigest(),
        "source_changed": False,
        "runtime_switched": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=sorted(SOURCES), required=True)
    parser.add_argument("--installation-id", required=True)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        sys.stdout.buffer.write(
            export(
                Path(SOURCES[arguments.role]), arguments.role, arguments.installation_id
            )
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
