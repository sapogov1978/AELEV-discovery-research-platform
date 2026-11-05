"""Compute-side enrollment: only CSRs leave this machine, never private keys."""

from __future__ import annotations

import hashlib
import http.client
import importlib
import json
import re
import ssl
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID

from .compute_transport import origin
from .events import encode, object_value
from .installation_pki import atomic, key_bytes, request


def owner_root(root: Path, *, read_only: bool = False) -> Path:
    """Reuse the shipped owner's existing native/storage safety implementation."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
    artifacts = importlib.import_module("asc_host_artifacts")
    return Path(
        artifacts.owner_root(root, read_only=True)
        if read_only
        else artifacts.owner_root(root)
    )


def own_key(path: Path) -> rsa.RSAPrivateKey:
    if path.is_symlink():
        raise ValueError("ASC_INSTALL_CLIENT_KEY_SYMLINK")
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("ASC_INSTALL_CLIENT_KEY_INVALID")
        return key
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    atomic(path, key_bytes(key))
    return key


def reserve_root(
    root: Path, role: str, installation: str, *, read_only: bool = False
) -> Path:
    """Never adopt another component's nonempty volume merely by owner name."""
    if role not in {
        "control-operator",
        "control-client",
        "compute",
        "installer-control",
        "installer-compute",
    }:
        raise ValueError("ASC_INSTALL_VOLUME_ROLE_INVALID")
    root = owner_root(root, read_only=read_only)
    marker = root / "installation-role.json"
    value = {
        "owner": "advance-screening",
        "role": role,
        "installation_id": installation,
    }
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_bytes()) != value:
            raise ValueError("ASC_INSTALL_VOLUME_ROLE_MISMATCH")
    else:
        if read_only:
            raise ValueError("ASC_INSTALL_VOLUME_ROLE_MISMATCH")
        if any(path.name != "owner.json" for path in root.iterdir()):
            raise ValueError("ASC_INSTALL_EXISTING_VOLUME_PRESERVED")
        atomic(marker, encode(value))
    return root


def verify_leaf(
    raw: bytes,
    key: rsa.RSAPrivateKey,
    parent: x509.Certificate,
    uri: str,
    *,
    server: bool,
) -> None:
    certificate = x509.load_pem_x509_certificate(raw)
    expected = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    actual = certificate.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    names = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    now = datetime.now(UTC)
    if (
        actual != expected
        or names.get_values_for_type(x509.UniformResourceIdentifier) != [uri]
        or not certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc
        or certificate.extensions.get_extension_for_class(
            x509.BasicConstraints
        ).value.ca
        or list(
            certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        )
        != [
            (
                ExtendedKeyUsageOID.SERVER_AUTH
                if server
                else ExtendedKeyUsageOID.CLIENT_AUTH
            )
        ]
    ):
        raise ValueError("ASC_INSTALL_CERTIFICATE_SCOPE_INVALID")
    certificate.verify_directly_issued_by(parent)


def join(invitation_path: Path, root: Path) -> dict[str, Any]:
    """One initial protected invitation, with repeatable proof-of-possession."""
    if (
        invitation_path.is_symlink()
        or not invitation_path.is_file()
        or invitation_path.stat().st_size > 32768
    ):
        raise ValueError("ASC_INSTALL_INVITATION_INVALID")
    invitation = object_value(json.loads(invitation_path.read_bytes()))
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", invitation.get("token", "")):
        raise ValueError("ASC_INSTALL_INVITATION_TOKEN_INVALID")
    installation = invitation["installation_id"]
    host, port = origin({**invitation, "url": invitation["enrollment_url"]})
    origin({**invitation, "url": invitation["compute_url"]})
    root = reserve_root(root, "compute", installation)
    ca = invitation["ca_certificate"].encode()
    parent = x509.load_pem_x509_certificate(ca)
    registration = root / "registration"
    state = {
        "owner": "advance-screening",
        "installation_id": installation,
        "compute_url": invitation["compute_url"],
        "enrollment_url": invitation["enrollment_url"],
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
    }
    marker = registration / "approved.json"
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_bytes()) != state:
            raise ValueError("ASC_INSTALL_COMPUTE_ALREADY_OWNED")
    else:
        atomic(marker, encode(state))
    atomic(registration / "ca.crt", ca, 0o644)
    server_key = own_key(root / "tls/server.key")
    agent_key = own_key(registration / "client.key")
    payload = encode(
        {
            "server_csr": request(server_key, "server").decode(),
            "agent_csr": request(agent_key, "agent").decode(),
        }
    )
    context = ssl.create_default_context(cafile=str(registration / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    value: dict[str, Any] | None = None
    for attempt in range(3):
        connection = http.client.HTTPSConnection(
            host, port, context=context, timeout=30
        )
        try:
            connection.request(
                "POST",
                "/v1/enroll",
                payload,
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + invitation["token"],
                },
            )
            response = connection.getresponse()
            raw = response.read(32769)
            if response.status != 200 or len(raw) > 32768:
                raise ValueError("ASC_INSTALL_ENROLLMENT_REJECTED")
            value = object_value(json.loads(raw))
            break
        except (ssl.SSLError, ValueError):
            raise ValueError("ASC_INSTALL_ENROLLMENT_REJECTED") from None
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise ValueError("ASC_INSTALL_ENROLLMENT_UNAVAILABLE") from None
            time.sleep(attempt + 1)
        finally:
            connection.close()
    if value is None:
        raise ValueError("ASC_INSTALL_ENROLLMENT_UNAVAILABLE")
    if (
        value.get("owner") != "advance-screening"
        or value.get("installation_id") != installation
        or value.get("compute_url") != invitation["compute_url"]
        or value.get("ca_certificate") != invitation["ca_certificate"]
    ):
        raise ValueError("ASC_INSTALL_ENROLLMENT_RESPONSE_INVALID")
    validated: list[tuple[Path, bytes]] = []
    for field, key, output in (
        ("server_certificate", server_key, root / "tls/server.crt"),
        ("agent_certificate", agent_key, registration / "client.crt"),
    ):
        raw = value[field].encode()
        verify_leaf(
            raw,
            key,
            parent,
            "spiffe://drp.local/advance-screening/compute/" + installation,
            server=field == "server_certificate",
        )
        validated.append((output, raw))
    for output, raw in validated:
        atomic(output, raw, 0o644)
    atomic(root / "tls/client-ca.crt", ca, 0o644)
    atomic(root / "installation.json", encode(state))
    return state
