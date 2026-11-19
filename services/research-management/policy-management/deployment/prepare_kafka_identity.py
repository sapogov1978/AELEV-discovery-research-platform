"""Install one PMS Kafka identity locally, preserving issued certificate renewal."""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import stat
from pathlib import Path

FILES = ("ca.crt", "client.crt", "client.key")
MARKER = ".policy-management-kafka-identity.json"
UID = GID = 10001


def read_file(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("PMS_KAFKA_IDENTITY_REGULAR_FILE_REQUIRED")
        value = stream.read(65537)
    if not value or len(value) > 65536:
        raise ValueError("PMS_KAFKA_IDENTITY_FILE_INVALID")
    return value


def validate_pair(root: Path) -> None:
    try:
        context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        context.load_cert_chain(
            str(root / "client.crt"), str(root / "client.key"), password=lambda: ""
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ValueError("PMS_KAFKA_IDENTITY_TLS_INVALID") from None


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prepare(source: Path, target: Path, purpose: str) -> dict[str, str]:
    if purpose not in {"runtime", "admin"}:
        raise ValueError("PMS_KAFKA_IDENTITY_PURPOSE_INVALID")
    if source.is_symlink() or target.is_symlink():
        raise ValueError("PMS_KAFKA_IDENTITY_DIRECTORY_REQUIRED")
    material = {name: read_file(source / name) for name in FILES}
    bindings = {
        name: hashlib.sha256(material[name]).hexdigest()
        for name in ("ca.crt", "client.key")
    }
    expected = {
        "schema_version": 1,
        "owner": "policy-management",
        "purpose": purpose,
        "bindings": bindings,
    }
    target.mkdir(parents=True, exist_ok=True)
    if list(target.iterdir()):
        if {path.name for path in target.iterdir()} != {*FILES, MARKER}:
            raise ValueError("PMS_KAFKA_IDENTITY_FOREIGN_OR_PARTIAL")
        if json.loads(read_file(target / MARKER)) != expected:
            raise ValueError("PMS_KAFKA_IDENTITY_BINDING_CHANGED")
        directory = target.stat()
        if (directory.st_uid, directory.st_gid, stat.S_IMODE(directory.st_mode)) != (
            UID,
            GID,
            0o700,
        ):
            raise ValueError("PMS_KAFKA_IDENTITY_PERMISSIONS_CHANGED")
        for name in (*FILES, MARKER):
            path = target / name
            value = read_file(path)
            info = path.stat()
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                UID,
                GID,
                0o600,
            ):
                raise ValueError("PMS_KAFKA_IDENTITY_PERMISSIONS_CHANGED")
            if name in bindings and value != material[name]:
                raise ValueError("PMS_KAFKA_IDENTITY_BINDING_CHANGED")
        validate_pair(target)
        return {"owner": "policy-management", "purpose": purpose, "state": "PRESERVED"}
    validate_pair(source)
    target.chmod(0o700)
    os.chown(target, UID, GID)
    for name, value in {
        **material,
        MARKER: json.dumps(expected, sort_keys=True).encode(),
    }.items():
        path = target / name
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(value)
            os.fchown(output.fileno(), UID, GID)
            os.fchmod(output.fileno(), 0o600)
            output.flush()
            os.fsync(output.fileno())
    sync_directory(target)
    return {"owner": "policy-management", "purpose": purpose, "state": "PREPARED"}


if __name__ == "__main__":
    os.umask(0o077)
    print(
        json.dumps(
            prepare(
                Path("/run/secrets/kafka-source"),
                Path("/run/secrets/kafka-identity"),
                os.environ["AELEV_PMS_KAFKA_IDENTITY_PURPOSE"],
            )
        )
    )
