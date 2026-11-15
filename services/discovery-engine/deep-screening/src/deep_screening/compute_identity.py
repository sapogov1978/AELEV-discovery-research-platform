"""Owner-local, renewable client identity for the opaque HTTPS port."""

from __future__ import annotations

import hashlib
import json
import re
import ssl
import stat
from datetime import UTC, datetime
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, Request

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

OWNER = "deep-screening"


class IdentityUnavailable(ValueError):
    """Missing, changed or invalid identity never selects a fallback."""


class PeerIdentityRejected(ssl.SSLCertVerificationError):
    """A CA-trusted peer still needs the exact authorized URI."""


def file_bytes(path: Path, limit: int = 131072) -> bytes:
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise IdentityUnavailable
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise IdentityUnavailable
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise IdentityUnavailable
    return raw


def object_bytes(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise IdentityUnavailable
    return cast(dict[str, Any], value)


def scoped_uri(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 1024:
        return False
    parsed = urlsplit(value)
    trust_domain = parsed.netloc
    if len(trust_domain) > 253 or any(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) is None
        for part in trust_domain.split(".")
    ):
        return False
    prefix = "/" + OWNER + "/"
    return (
        parsed.scheme == "spiffe"
        and not parsed.query
        and not parsed.fragment
        and parsed.path.startswith(prefix)
        and all(
            part not in {".", ".."}
            and re.fullmatch(r"[A-Za-z0-9._~-]{1,128}", part) is not None
            for part in parsed.path[len(prefix) :].split("/")
        )
    )


def certificates(raw: bytes) -> list[x509.Certificate]:
    blocks = re.findall(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", raw, re.S
    )
    if not blocks or len(blocks) > 64:
        raise IdentityUnavailable
    return [x509.load_pem_x509_certificate(block) for block in blocks]


def verify_owned(
    chain: bytes, key: bytes, bundle: bytes, own_id: str
) -> x509.Certificate:
    leaves, roots = certificates(chain), certificates(bundle)
    leaf = leaves[0]
    now = datetime.now(UTC)
    private = serialization.load_pem_private_key(key, password=None)
    public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    if (
        private.public_key().public_bytes(*public)
        != leaf.public_key().public_bytes(*public)
        or leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        or leaf.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.UniformResourceIdentifier)
        != [own_id]
        or x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH
        not in leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        or not leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc
    ):
        raise IdentityUnavailable
    for index, child in enumerate(leaves):
        parents = leaves[index + 1 : index + 2] or [
            root for root in roots if root.subject == child.issuer
        ]
        verified = False
        for parent in parents:
            if (
                not parent.extensions.get_extension_for_class(
                    x509.BasicConstraints
                ).value.ca
                or not parent.not_valid_before_utc <= now < parent.not_valid_after_utc
            ):
                continue
            try:
                child.verify_directly_issued_by(parent)
                verified = True
                break
            except (InvalidSignature, ValueError):
                continue
        if not verified:
            raise IdentityUnavailable
    return leaf


class ClientIdentity:
    def __init__(self, root: Path | None, environment: str) -> None:
        self.root, self.environment = root, environment
        self.policy_raw: bytes | None = None
        self.fingerprint: str | None = None
        self.context: ssl.SSLContext | None = None

    def current(self) -> tuple[ssl.SSLContext, str]:
        try:
            return self._current()
        except (OSError, ValueError, KeyError, TypeError, x509.ExtensionNotFound):
            raise IdentityUnavailable from None

    def _current(self) -> tuple[ssl.SSLContext, str]:
        if self.root is None:
            raise IdentityUnavailable
        raw = file_bytes(self.root / "identity.json", 16384)
        policy = object_bytes(raw)
        if (
            self.policy_raw is not None
            and raw != self.policy_raw
            or set(policy)
            != {
                "schema_version",
                "environment",
                "delivery",
                "server_spiffe_id",
                "client_spiffe_id",
            }
            or type(policy["schema_version"]) is not int
            or policy["schema_version"] != 1
            or self.environment not in {"local", "test", "production"}
            or policy["environment"] != self.environment
            or policy["delivery"] not in {"spire-file-v1", "pem-files-v1"}
            or self.environment == "production"
            and policy["delivery"] != "spire-file-v1"
            or not scoped_uri(policy["server_spiffe_id"])
            or not scoped_uri(policy["client_spiffe_id"])
            or policy["server_spiffe_id"] == policy["client_spiffe_id"]
            or urlsplit(cast(str, policy["server_spiffe_id"])).netloc
            != urlsplit(cast(str, policy["client_spiffe_id"])).netloc
        ):
            raise IdentityUnavailable
        self.policy_raw = raw
        metadata = None
        if policy["delivery"] == "spire-file-v1":
            metadata = object_bytes(file_bytes(self.root / "current.json", 16384))
            now = datetime.now(UTC)
            updated = datetime.fromisoformat(metadata["updated_at"])
            expires = datetime.fromisoformat(metadata["expires_at"])
            generation = metadata["generation"]
            if (
                metadata.get("owner") != "spire-svid-delivery"
                or type(metadata.get("schema_version")) is not int
                or metadata["schema_version"] != 1
                or metadata.get("state") != "READY"
                or metadata.get("environment") != self.environment
                or metadata.get("spiffe_id") != policy["client_spiffe_id"]
                or updated.tzinfo is None
                or expires.tzinfo is None
                or not 0 <= (now - updated).total_seconds() <= 20
                or not 1 < (expires - now).total_seconds() <= 3900
                or not isinstance(generation, str)
                or re.fullmatch(r"[0-9a-f]{64}", generation) is None
            ):
                raise IdentityUnavailable
            directory = self.root / "generations" / generation
            cert, key, bundle = directory / "tls.pem", None, directory / "bundle.pem"
        else:
            cert, key, bundle = [
                self.root / name for name in ("client.crt", "client.key", "ca.crt")
            ]
        material = file_bytes(cert)
        private = file_bytes(key) if key is not None else material
        trust = file_bytes(bundle)
        if (key or cert).stat().st_mode & 0o077:
            raise IdentityUnavailable
        if metadata is not None and (
            hashlib.sha256(material).hexdigest() != metadata.get("tls_sha256")
            or hashlib.sha256(trust).hexdigest() != metadata.get("bundle_sha256")
        ):
            raise IdentityUnavailable
        leaf = verify_owned(material, private, trust, policy["client_spiffe_id"])
        if metadata is not None and (
            leaf.not_valid_after_utc != datetime.fromisoformat(metadata["expires_at"])
            or str(leaf.serial_number) != metadata.get("serial")
        ):
            raise IdentityUnavailable
        fingerprint = hashlib.sha256(material + private + trust).hexdigest()
        if self.context is None or fingerprint != self.fingerprint:
            context = ssl.create_default_context(cadata=trust.decode("ascii"))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(str(cert), str(key) if key is not None else None)
            self.context, self.fingerprint = context, fingerprint
        return self.context, cast(str, policy["server_spiffe_id"])


class ExactPeerConnection(HTTPSConnection):
    def __init__(self, host: str, peer_id: str, **kwargs: Any) -> None:
        self.peer_id = peer_id
        super().__init__(host, **kwargs)

    def connect(self) -> None:
        super().connect()
        if not isinstance(self.sock, ssl.SSLSocket) or [
            value
            for kind, value in (self.sock.getpeercert() or {}).get("subjectAltName", ())
            if kind == "URI"
        ] != [self.peer_id]:
            self.close()
            raise PeerIdentityRejected("DSS_MODEL_PEER_IDENTITY_REJECTED")


class IdentityHTTPSHandler(HTTPSHandler):
    def __init__(self, context: ssl.SSLContext, peer_id: str) -> None:
        super().__init__(context=context)
        self.context, self.peer_id = context, peer_id

    def https_open(self, req: Request) -> Any:
        def connection(host: str, **kwargs: Any) -> ExactPeerConnection:
            return ExactPeerConnection(host, self.peer_id, **kwargs)

        return self.do_open(connection, req, context=self.context)
