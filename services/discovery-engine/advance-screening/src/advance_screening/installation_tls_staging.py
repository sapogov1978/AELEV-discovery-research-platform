"""Refresh renewed leaves in unused staging, never issue or widen credentials."""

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
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization

from .events import object_value
from .installation_journal import reason
from .installation_material import FILES, LIMIT, existing, root_directory, seed

ROOT = Path("/var/lib/aelev-material")
CODE = "ASC_INSTALL_TLS_STAGING_VERIFIED"
PAIRS: dict[str, dict[str, tuple[str, str | None]]] = {
    "status": {"publisher.crt": ("publisher.key", None)},
    "database": {"client.crt": ("client.key", "ca.crt")},
    "telemetry-client": {"runtime.crt": ("runtime.key", None)},
    "telemetry-sender": {
        "sender.crt": ("sender.key", "sender-ca.crt"),
        "local-write.crt": ("local-write.key", "local-write-ca.crt"),
        "local-query.crt": ("local-query.key", "local-query-ca.crt"),
        "central-write.crt": ("central-write.key", None),
    },
}


def issuer_candidates(value: object, role: str) -> dict[str, str]:
    """Accept public candidate CAs, not trust changes or private-key payloads."""
    if (
        not isinstance(value, dict)
        or role not in PAIRS
        or not value.keys() <= PAIRS[role].keys()
    ):
        raise ValueError("ASC_INSTALL_TLS_STAGING_ISSUERS_INVALID")
    result: dict[str, str] = {}
    for name, encoded in cast(dict[object, object], value).items():
        try:
            if (
                not isinstance(name, str)
                or not isinstance(encoded, str)
                or len(encoded) > 350000
            ):
                raise ValueError
            raw = base64.b64decode(encoded, validate=True)
            if (
                not 0 < len(raw) <= 256 * 1024
                or re.fullmatch(
                    rb"(?:-----BEGIN CERTIFICATE-----\r?\n"
                    rb"[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*)+",
                    raw,
                )
                is None
            ):
                raise ValueError
            certificates = x509.load_pem_x509_certificates(raw)
            if not 1 <= len(certificates) <= 8 or any(
                not certificate.extensions.get_extension_for_class(
                    x509.BasicConstraints
                ).value.ca
                for certificate in certificates
            ):
                raise ValueError
        except (ValueError, TypeError, x509.ExtensionNotFound, x509.DuplicateExtension):
            raise ValueError("ASC_INSTALL_TLS_STAGING_ISSUERS_INVALID") from None
        result[name] = encoded
    return result


def issuer_inputs(value: object) -> dict[str, dict[str, str]]:
    """Validate the bounded public operator input before any Docker action."""
    if not isinstance(value, dict) or not value.keys() <= PAIRS.keys():
        raise ValueError("ASC_INSTALL_TLS_STAGING_ISSUERS_INVALID")
    result: dict[str, dict[str, str]] = {}
    for role, candidates in cast(dict[object, object], value).items():
        if not isinstance(role, str):
            raise ValueError("ASC_INSTALL_TLS_STAGING_ISSUERS_INVALID")
        result[role] = issuer_candidates(candidates, role)
    return result


def validate_renewal(raw: bytes, previous: bytes, key: bytes, ca: bytes) -> None:
    """An existing exact identity/profile may receive only a newer valid leaf."""
    try:
        old = x509.load_pem_x509_certificate(previous)
        new = x509.load_pem_x509_certificate(raw)
        public = serialization.load_pem_private_key(key, password=None).public_key()
        public_bytes = public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        now = datetime.now(UTC)
        stable_old = [
            extension
            for extension in old.extensions
            if not isinstance(
                extension.value,
                x509.SubjectKeyIdentifier | x509.AuthorityKeyIdentifier,
            )
        ]
        stable_new = [
            extension
            for extension in new.extensions
            if not isinstance(
                extension.value,
                x509.SubjectKeyIdentifier | x509.AuthorityKeyIdentifier,
            )
        ]
        if (
            old.subject != new.subject
            or old.issuer != new.issuer
            or stable_old != stable_new
            or new.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            or not new.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            or not new.not_valid_before_utc <= now < new.not_valid_after_utc
            or new.not_valid_after_utc < old.not_valid_after_utc
            or new.not_valid_before_utc < old.not_valid_before_utc
            or any(
                extension.critical
                and isinstance(extension.value, x509.UnrecognizedExtension)
                for extension in new.extensions
            )
            or any(
                certificate.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                != public_bytes
                for certificate in (old, new)
            )
        ):
            raise ValueError
        authorities = x509.load_pem_x509_certificates(ca)
        valid_authorities: list[x509.Certificate] = []
        for authority in authorities:
            if (
                not authority.not_valid_before_utc
                <= now
                < authority.not_valid_after_utc
                or not authority.extensions.get_extension_for_class(
                    x509.BasicConstraints
                ).value.ca
            ):
                raise ValueError
            valid_authorities.append(authority)
        same_authority_verified = False
        for authority in valid_authorities:
            try:
                old.verify_directly_issued_by(authority)
                new.verify_directly_issued_by(authority)
                same_authority_verified = True
                break
            except (InvalidSignature, ValueError, TypeError):
                pass
        if not same_authority_verified:
            raise ValueError
    except (
        InvalidSignature,
        UnsupportedAlgorithm,
        ValueError,
        TypeError,
        x509.ExtensionNotFound,
        x509.DuplicateExtension,
    ):
        raise ValueError("ASC_INSTALL_TLS_STAGING_CERTIFICATE_REJECTED") from None


def refresh(
    root: Path,
    document: dict[str, Any],
    installation: str,
    *,
    issuers: object = None,
) -> dict[str, Any]:
    """Caller fences consumers; canonical seed owns scope and interrupted writes."""
    role = document.get("role")
    if (
        document.get("owner") != "advance-screening"
        or type(document.get("schema_version")) is not int
        or document["schema_version"] != 1
        or document.get("installation_id") != installation
        or not isinstance(role, str)
        or role not in PAIRS
        or not isinstance(document.get("files"), dict)
        or set(document["files"]) != FILES[role]
    ):
        raise ValueError("ASC_INSTALL_TLS_STAGING_SCOPE_INVALID")
    candidates = issuer_candidates({} if issuers is None else issuers, role)
    with tempfile.TemporaryDirectory(prefix="asc-tls-source-") as directory:
        source = Path(directory).resolve()
        seed(source, document)
        content = {
            name: existing(source / name, 0o600)
            for name in FILES[role]
            if (source / name).exists()
        }
    root_directory(root)
    if root.stat().st_uid != os.getuid() or stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("ASC_INSTALL_TLS_STAGING_ROOT_UNSAFE")
    if not any(root.iterdir()):
        return {"ready": True, "code": CODE}
    marker = object_value(json.loads(existing(root / ".asc-material.json", 0o600)))
    managed = object_value(marker.get("files"))
    wanted = {name: hashlib.sha256(raw).hexdigest() for name, raw in content.items()}
    if marker.get("pending") and marker["pending"] != wanted:
        raise ValueError("ASC_INSTALL_MATERIAL_OPERATION_CHANGED")
    previous = {
        name: existing(root / name, 0o600)
        for name in FILES[role]
        if (root / name).exists()
    }
    if previous == content and not marker.get("pending"):
        seed(root, document, verify_only=True)
        return {"ready": True, "code": CODE}
    if (
        marker.get("pending") == wanted
        and all(content.get(name) == raw for name, raw in previous.items())
        and all(wanted.get(name) == digest for name, digest in managed.items())
    ):
        seed(root, document)
        seed(root, document, verify_only=True)
        return {"ready": True, "code": CODE}
    if any(
        hashlib.sha256(raw).hexdigest() != managed.get(name)
        and not (
            marker.get("pending") == wanted
            and hashlib.sha256(raw).hexdigest() == wanted.get(name)
        )
        for name, raw in previous.items()
    ):
        raise ValueError("ASC_INSTALL_MANAGED_MATERIAL_CHANGED")
    if previous.keys() != content.keys() or any(
        previous[name] != content[name]
        or managed.get(name) != hashlib.sha256(previous[name]).hexdigest()
        for name in content.keys() - PAIRS[role].keys()
    ):
        raise ValueError("ASC_INSTALL_TLS_STAGING_TRUST_CHANGED")
    for name, (key, ca) in PAIRS[role].items():
        if not {name, key} <= content.keys() or ca is not None and ca not in content:
            raise ValueError("ASC_INSTALL_TLS_STAGING_SCOPE_INVALID")
        if name in candidates:
            authority = base64.b64decode(candidates[name], validate=True)
        elif ca is None:
            raise ValueError("ASC_INSTALL_TLS_STAGING_ISSUER_REQUIRED")
        else:
            authority = previous[ca]
        validate_renewal(content[name], previous[name], previous[key], authority)
    seed(root, document, replace=True)
    seed(root, document, verify_only=True)
    return {"ready": True, "code": CODE}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--role", choices=sorted(PAIRS), required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
        document = object_value(json.loads(raw))
        issuers = document.pop("issuer_certificates", None)
        if document.get("role") != args.role:
            raise ValueError("ASC_INSTALL_TLS_STAGING_SCOPE_INVALID")
        result = refresh(ROOT, document, args.installation_id, issuers=issuers)
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
