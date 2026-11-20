"""Owner-local initial TLS pair delivery; never an issuer or renewal writer."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

OWNER = "zone-ingestion"
USERS = {"api": (10001, 10001), "ui": (101, 101), "operator-ingress": (0, 0)}
PAIR = ("server.crt", "server.key")
MARKER = ".operator-identity.json"


def require(value: bool, code: str) -> None:
    if not value:
        raise ValueError("OPERATOR_IDENTITY_" + code)


def directory(path: Path) -> None:
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022, "DIRECTORY_INVALID"
    )


def read(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and 0 < info.st_size <= 65536
            and stat.S_IMODE(info.st_mode) in {0o600, 0o640},
            "FILE_INVALID",
        )
        raw = stream.read(65537)
        require(len(raw) == info.st_size, "FILE_CHANGED")
        return raw


def identity(material: dict[str, bytes], *, current: bool) -> dict[str, Any]:
    chain = x509.load_pem_x509_certificates(material["server.crt"])
    require(1 <= len(chain) <= 8, "CHAIN_INVALID")
    certificate = chain[0]
    key = serialization.load_pem_private_key(material["server.key"], password=None)
    public = serialization.PublicFormat.SubjectPublicKeyInfo
    encoding = serialization.Encoding.DER
    require(
        key.public_key().public_bytes(encoding, public)
        == certificate.public_key().public_bytes(encoding, public),
        "KEY_PAIR_INVALID",
    )
    require(
        not certificate.extensions.get_extension_for_class(
            x509.BasicConstraints
        ).value.ca
        and ExtendedKeyUsageOID.SERVER_AUTH
        in certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value,
        "LEAF_PURPOSE_INVALID",
    )
    names = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    require(len(names) > 0, "LEAF_NAMES_REQUIRED")
    if current:
        now = datetime.now(UTC)
        require(
            certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc,
            "LEAF_EXPIRED",
        )
    return {
        "subject": certificate.subject.rfc4514_string(),
        "names": sorted((type(name).__name__, str(name.value)) for name in names),
    }


def write(path: Path, raw: bytes, uid: int, gid: int) -> None:
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(descriptor, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        os.fchown(stream.fileno(), uid, gid)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def sync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prepare(source: Path, target: Path, purpose: str) -> dict[str, str]:
    require(purpose in USERS, "PURPOSE_INVALID")
    uid, gid = USERS[purpose]
    directory(source)
    require(
        {path.name for path in source.iterdir()} == set(PAIR), "SOURCE_SCOPE_INVALID"
    )
    material = {name: read(source / name) for name in PAIR}
    scope = identity(material, current=False)
    # JSON round-trip gives an identical representation of SAN tuples on replay.
    expected = json.loads(
        json.dumps(
            {
                "schema_version": 1,
                "owner": OWNER,
                "purpose": purpose,
                "uid": uid,
                "gid": gid,
                "key_sha256": hashlib.sha256(material["server.key"]).hexdigest(),
                "identity": scope,
            },
            sort_keys=True,
        )
    )
    directory(target)
    entries = {path.name for path in target.iterdir()}
    if entries:
        require(entries == {*PAIR, MARKER}, "FOREIGN_OR_PARTIAL_TARGET")
        require(json.loads(read(target / MARKER)) == expected, "BINDING_CHANGED")
        metadata = target.stat()
        require(
            metadata.st_uid == uid
            and metadata.st_gid == gid
            and stat.S_IMODE(metadata.st_mode) == 0o700,
            "TARGET_PERMISSIONS_INVALID",
        )
        for name in (*PAIR, MARKER):
            info = (target / name).lstat()
            require(
                info.st_uid == uid
                and info.st_gid == gid
                and stat.S_IMODE(info.st_mode) == 0o600,
                "TARGET_PERMISSIONS_INVALID",
            )
        installed = {name: read(target / name) for name in PAIR}
        require(installed["server.key"] == material["server.key"], "BINDING_CHANGED")
        require(
            json.loads(json.dumps(identity(installed, current=True)))
            == expected["identity"],
            "INSTALLED_IDENTITY_CHANGED",
        )
        return {"owner": OWNER, "purpose": purpose, "state": "PRESERVED"}
    metadata = target.stat()
    require(
        metadata.st_uid == os.geteuid() and metadata.st_gid == os.getegid(),
        "EMPTY_TARGET_OWNER_INVALID",
    )
    identity(material, current=True)
    # An interruption leaves an explicit incomplete target. Never repair it.
    write(
        target / ".initializing",
        json.dumps(expected, sort_keys=True).encode() + b"\n",
        uid,
        gid,
    )
    for name in PAIR:
        write(target / name, material[name], uid, gid)
    target.chmod(0o700)
    os.rename(target / ".initializing", target / MARKER)
    os.chown(target, uid, gid)
    sync(target)
    return {"owner": OWNER, "purpose": purpose, "state": "PREPARED"}


def main() -> None:
    try:
        result = prepare(
            Path("/run/secrets/operator-source"),
            Path("/run/secrets/operator-target"),
            os.environ.get("OPERATOR_IDENTITY_PURPOSE", ""),
        )
    except (ValueError, OSError, KeyError, TypeError, x509.ExtensionNotFound) as error:
        code = str(error)
        if (
            not code.startswith("OPERATOR_IDENTITY_")
            or not code.removeprefix("OPERATOR_IDENTITY_").replace("_", "").isupper()
        ):
            code = "OPERATOR_IDENTITY_INPUT_OR_TARGET_INVALID"
        print(json.dumps({"status": "BLOCKED", "code": code}))
        raise SystemExit(2) from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
