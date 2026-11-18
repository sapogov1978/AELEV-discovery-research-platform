"""Owner-local SQL credential bootstrap; preserve installed certificate renewals."""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import stat
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

FILES = ("url", "ca.crt", "client.crt", "client.key")
BINDINGS = ("url", "ca.crt", "client.key")
OWNER = "policy-management"
PREFIX = "AELEV_PMS_"
MARKER = ".policy-management-database-identity.json"


def read_file(path: Path) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("DATABASE_IDENTITY_REGULAR_FILES_REQUIRED")
    value = path.read_bytes()
    if not value or len(value) > 65536:
        raise ValueError("DATABASE_IDENTITY_FILE_INVALID")
    return value


def validate_url(value: bytes) -> None:
    try:
        text = value.decode("utf-8").strip()
        parsed = urlsplit(text)
        options = parse_qs(parsed.query, keep_blank_values=True)
        owned = (
            parsed.scheme == "postgresql+psycopg"
            and unquote(parsed.username or "")
            == os.environ.get(PREFIX + "DATABASE_USER", "policy_management")
            and unquote(parsed.path)
            == "/" + os.environ.get(PREFIX + "DATABASE_NAME", "policy_management")
            and not parsed.fragment
            and not any(character in text for character in ("\n", "\r", "\0"))
            and bool(parsed.hostname or options.get("host"))
        )
    except (ValueError, UnicodeError):
        raise ValueError("DATABASE_IDENTITY_URL_INVALID") from None
    if not owned:
        raise ValueError("DATABASE_IDENTITY_URL_INVALID")
    if options.get("sslmode") != ["verify-full"]:
        raise ValueError("DATABASE_IDENTITY_VERIFY_FULL_REQUIRED")
    if options.get("target_session_attrs") != ["read-write"]:
        raise ValueError("DATABASE_IDENTITY_WRITER_SELECTION_REQUIRED")
    for parameter, name in (
        ("sslrootcert", "ca.crt"),
        ("sslcert", "client.crt"),
        ("sslkey", "client.key"),
    ):
        if options.get(parameter) != ["/run/secrets/database-client/" + name]:
            raise ValueError("DATABASE_IDENTITY_OWNER_TLS_FILES_REQUIRED")


def pair(root: Path) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_cert_chain(
            str(root / "client.crt"), str(root / "client.key"), password=lambda: ""
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ValueError("DATABASE_IDENTITY_KEY_PAIR_INVALID") from None


def prepare(source: Path, target: Path) -> dict[str, str]:
    if source.is_symlink() or target.is_symlink():
        raise ValueError("DATABASE_IDENTITY_DIRECTORY_REQUIRED")
    material = {name: read_file(source / name) for name in FILES}
    validate_url(material["url"])
    expected = {
        "schema_version": 1,
        "owner": OWNER,
        "bindings": {
            name: hashlib.sha256(material[name]).hexdigest() for name in BINDINGS
        },
    }
    target.mkdir(parents=True, exist_ok=True)
    if list(target.iterdir()):
        if {path.name for path in target.iterdir()} != {*FILES, MARKER}:
            raise ValueError("DATABASE_IDENTITY_FOREIGN_OR_PARTIAL")
        if json.dumps(
            json.loads(read_file(target / MARKER)), sort_keys=True
        ) != json.dumps(expected, sort_keys=True):
            raise ValueError("DATABASE_IDENTITY_BINDING_CHANGED")
        for name in FILES:
            existing = read_file(target / name)
            if name in BINDINGS and existing != material[name]:
                raise ValueError("DATABASE_IDENTITY_BINDING_CHANGED")
        pair(target)
        return {"owner": OWNER, "state": "PRESERVED"}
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
    return {"owner": OWNER, "state": "PREPARED"}


if __name__ == "__main__":
    print(
        json.dumps(
            prepare(
                Path("/run/secrets/database-client-source"),
                Path("/run/secrets/database-client"),
            )
        )
    )
