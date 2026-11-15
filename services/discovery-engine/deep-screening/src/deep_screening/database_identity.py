"""Prepare only this owner's SQL client volume; preserve delivered renewals."""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import stat
from pathlib import Path

from .database import validate_database_url

FILES = ("url", "ca.crt", "client.crt", "client.key")
BINDINGS = ("url", "ca.crt", "client.key")
MARKER = ".deep-screening-database-identity.json"


def read_file(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("DSS_DATABASE_IDENTITY_REGULAR_FILES_REQUIRED")
    value = path.read_bytes()
    if not value or len(value) > 65536:
        raise ValueError("DSS_DATABASE_IDENTITY_FILE_INVALID")
    return value


def pair(root: Path) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_cert_chain(
            str(root / "client.crt"), str(root / "client.key"), password=lambda: ""
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ValueError("DSS_DATABASE_IDENTITY_KEY_PAIR_INVALID") from None


def prepare(source: Path, target: Path) -> dict[str, object]:
    if source.is_symlink() or target.is_symlink():
        raise ValueError("DSS_DATABASE_IDENTITY_DIRECTORY_REQUIRED")
    material = {name: read_file(source / name) for name in FILES}
    validate_database_url(material["url"].decode("utf-8").strip())
    expected = {
        "schema_version": 1,
        "owner": "deep-screening",
        "bindings": {
            name: hashlib.sha256(material[name]).hexdigest() for name in BINDINGS
        },
    }
    target.mkdir(parents=True, exist_ok=True)
    if list(target.iterdir()):
        if set(p.name for p in target.iterdir()) != {*FILES, MARKER}:
            raise ValueError("DSS_DATABASE_IDENTITY_FOREIGN_OR_PARTIAL")
        if json.dumps(
            json.loads(read_file(target / MARKER)), sort_keys=True
        ) != json.dumps(expected, sort_keys=True):
            raise ValueError("DSS_DATABASE_IDENTITY_BINDING_CHANGED")
        for name in FILES:
            existing = read_file(target / name)
            if name in BINDINGS and existing != material[name]:
                raise ValueError("DSS_DATABASE_IDENTITY_BINDING_CHANGED")
        pair(target)
        return {"owner": "deep-screening", "state": "PRESERVED"}
    pair(source)
    target.chmod(0o700)
    os.chown(target, 10001, 10001)
    for name in FILES:
        with (target / name).open("xb") as output:
            output.write(material[name])
            output.flush()
            os.fsync(output.fileno())
        (target / name).chmod(0o600)
        os.chown(target / name, 10001, 10001)
    with (target / MARKER).open("x", encoding="utf-8") as output:
        json.dump(expected, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    (target / MARKER).chmod(0o600)
    os.chown(target / MARKER, 10001, 10001)
    return {"owner": "deep-screening", "state": "PREPARED"}


if __name__ == "__main__":
    print(
        json.dumps(prepare(Path("/run/source/database"), Path("/run/secrets/database")))
    )
