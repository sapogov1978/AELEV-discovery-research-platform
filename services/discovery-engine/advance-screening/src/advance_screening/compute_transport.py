"""Strict mTLS transport for a different machine owned by this installation."""

from __future__ import annotations

import http.client
import re
import ssl
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from . import workload_identity
from .model_runtime import ModelUnavailable

TRANSPORT = "https-mtls"


class IdentityConnection(http.client.HTTPSConnection):
    """Hostname validation and an exact SPIFFE peer identity are both required."""

    expected_peer: str

    def connect(self) -> None:
        super().connect()
        if self.sock is None or not workload_identity.peer_matches(
            cast(ssl.SSLSocket, self.sock).getpeercert() or {}, self.expected_peer
        ):
            self.close()
            raise ssl.SSLCertVerificationError("ASC_SPIRE_PEER_IDENTITY_REJECTED")


def origin(descriptor: dict[str, Any]) -> tuple[str, int]:
    """Accept an explicit HTTPS origin, never credentials or a proxy path."""
    try:
        value = descriptor["url"]
        if not isinstance(value, str):
            raise ValueError
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(char.isspace() or ord(char) < 32 for char in value)
            or descriptor.get("owner") != "advance-screening"
            or not re.fullmatch(
                r"[a-zA-Z0-9._-]{1,128}", descriptor.get("installation_id", "")
            )
        ):
            raise ValueError
        port = 443 if parsed.port is None else parsed.port
        if not 1 <= port <= 65535:
            raise ValueError
        return parsed.hostname, port
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ModelUnavailable("ASC_QWEN_REMOTE_DESCRIPTOR_INVALID") from None


def connection(
    root: Path, descriptor: dict[str, Any], timeout: int
) -> http.client.HTTPSConnection:
    """Use only this installation's fixed credential files, with hostname checks."""
    host, port = origin(descriptor)
    if descriptor.get("identity_source") == "spire-file-v1":
        try:
            trust = descriptor["trust_domain"]
            material = workload_identity.read(
                root / "svid",
                workload_identity.identity(
                    trust, "control", descriptor["installation_id"]
                ),
                descriptor["environment"],
            )
            context = ssl.create_default_context(cafile=str(material.bundle))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(str(material.tls))
            result = IdentityConnection(host, port, context=context, timeout=timeout)
            result.expected_peer = workload_identity.identity(
                trust, "compute", descriptor["installation_id"]
            )
            return result
        except (OSError, ValueError, KeyError, TypeError):
            raise ModelUnavailable("ASC_QWEN_SPIRE_IDENTITY_NOT_READY") from None
    if descriptor.get("environment") == "production":
        raise ModelUnavailable("ASC_QWEN_PRODUCTION_SPIRE_REQUIRED")
    paths = [root / name for name in ("ca.crt", "client.crt", "client.key")]
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ModelUnavailable("ASC_QWEN_REMOTE_CREDENTIALS_INVALID")
    try:
        context = ssl.create_default_context(cafile=str(paths[0]))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(paths[1]), str(paths[2]))
    except (OSError, ValueError):
        raise ModelUnavailable("ASC_QWEN_REMOTE_CREDENTIALS_INVALID") from None
    return http.client.HTTPSConnection(host, port, context=context, timeout=timeout)
