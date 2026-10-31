"""Read a pinned SPIRE file-delivery generation; never use stale credentials."""

from __future__ import annotations

import hashlib
import json
import re
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509

from .events import object_value


@dataclass(frozen=True)
class Material:
    generation: str
    tls: Path
    bundle: Path


def identity(trust_domain: str, role: str, installation_id: str) -> str:
    if (
        re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", trust_domain) is None
        or len(trust_domain) > 253
        or any(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) is None
            for part in trust_domain.split(".")
        )
        or role not in {"control", "compute"}
        or re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", installation_id) is None
        or installation_id in {".", ".."}
    ):
        raise ValueError("ASC_SPIRE_IDENTITY_INVALID")
    return f"spiffe://{trust_domain}/advance-screening/{role}/{installation_id}"


def read(root: Path, expected: str, environment: str) -> Material:
    try:
        path = root / "current.json"
        if (
            any(parent.is_symlink() for parent in (path, *path.parents))
            or path.stat().st_size > 16384
        ):
            raise ValueError
        value = object_value(json.loads(path.read_bytes()))
        now = datetime.now(UTC)
        updated = datetime.fromisoformat(value["updated_at"])
        expires = datetime.fromisoformat(value["expires_at"])
        generation = value["generation"]
        if (
            environment not in {"local", "test", "production"}
            or value.get("owner") != "spire-svid-delivery"
            or value.get("schema_version") != 1
            or type(value.get("schema_version")) is not int
            or value.get("state") != "READY"
            or value.get("environment") != environment
            or value.get("spiffe_id") != expected
            or updated.tzinfo is None
            or expires.tzinfo is None
            or not 0 <= (now - updated).total_seconds() <= 20
            or not 1 < (expires - now).total_seconds() <= 3900
            or not isinstance(generation, str)
            or re.fullmatch(r"[0-9a-f]{64}", generation) is None
        ):
            raise ValueError
        directory = root / "generations" / generation
        paths = [directory / name for name in ("tls.pem", "bundle.pem")]
        for file, field in zip(paths, ("tls_sha256", "bundle_sha256"), strict=True):
            if (
                any(parent.is_symlink() for parent in (file, *file.parents))
                or file.stat().st_size > 131072
                or hashlib.sha256(file.read_bytes()).hexdigest() != value.get(field)
            ):
                raise ValueError
        certificates = x509.load_pem_x509_certificates(paths[0].read_bytes())
        if not certificates:
            raise ValueError
        cert = certificates[0]
        if (
            cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value.get_values_for_type(x509.UniformResourceIdentifier)
            != [expected]
            or cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc
            or cert.not_valid_after_utc != expires
        ):
            raise ValueError
        return Material(generation, paths[0], paths[1])
    except (OSError, ValueError, KeyError, TypeError, x509.ExtensionNotFound):
        raise ValueError("ASC_SPIRE_IDENTITY_NOT_READY") from None


class ServerIdentity:
    def __init__(self, root: Path, expected: str, environment: str) -> None:
        self.root, self.expected, self.environment = root, expected, environment
        self.generation: str | None = None
        self.context: ssl.SSLContext | None = None

    def current(self) -> ssl.SSLContext:
        material = read(self.root, self.expected, self.environment)
        if self.context is None or material.generation != self.generation:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_cert_chain(str(material.tls))
            context.load_verify_locations(cafile=str(material.bundle))
            self.context, self.generation = context, material.generation
        return self.context


def peer_matches(certificate: dict[str, Any], expected: str) -> bool:
    return [
        value for kind, value in certificate.get("subjectAltName", ()) if kind == "URI"
    ] == [expected]
