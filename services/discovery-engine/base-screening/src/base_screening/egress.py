"""Validated identity-scoped connection to the infrastructure egress gateway."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from base_screening.environment import getenv

IdentityRevision = tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True, slots=True)
class GatewayConnection:
    """Fail-closed HTTP client configuration for the exploration gateway."""

    url: str
    ca_path: str | None
    client_cert_path: str | None
    client_key_path: str | None
    timeout_seconds: float

    @classmethod
    def from_env(cls, *, timeout_seconds: float) -> GatewayConnection:
        url = getenv("AELEV_BSS_EGRESS_GATEWAY_URL", "").strip()
        if not url:
            raise RuntimeError("exploration egress gateway is required")
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path.rstrip("/")
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("exploration egress gateway URL is invalid")
        ca_path = _optional_env("AELEV_BSS_EGRESS_GATEWAY_CA_PATH")
        cert_path = _optional_env("AELEV_BSS_EGRESS_CLIENT_CERT_PATH")
        key_path = _optional_env("AELEV_BSS_EGRESS_CLIENT_KEY_PATH")
        if (cert_path is None) != (key_path is None):
            raise RuntimeError("egress client certificate configuration is incomplete")
        if (
            parsed.scheme != "https"
            or ca_path is None
            or cert_path is None
            or key_path is None
        ):
            raise RuntimeError(
                "exploration gateway requires mutual TLS in every environment"
            )
        return cls(
            url=url.rstrip("/"),
            ca_path=ca_path,
            client_cert_path=cert_path,
            client_key_path=key_path,
            timeout_seconds=timeout_seconds,
        )

    def identity_revision(self) -> IdentityRevision:
        """Detect atomic identity replacement without reading private-key bytes."""
        result: list[tuple[int, int, int, int]] = []
        for name in (self.ca_path, self.client_cert_path, self.client_key_path):
            if name is not None:
                value = Path(name).stat()
                result.append(
                    (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
                )
        return tuple(result)

    def client(self, *, transport: httpx.BaseTransport | None = None) -> httpx.Client:
        context = ssl.create_default_context(cafile=self.ca_path)
        if self.client_cert_path is not None and self.client_key_path is not None:
            context.load_cert_chain(
                certfile=self.client_cert_path,
                keyfile=self.client_key_path,
            )
        return httpx.Client(
            verify=context,
            timeout=self.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            limits=httpx.Limits(
                max_connections=4, max_keepalive_connections=2, keepalive_expiry=30
            ),
        )


def _optional_env(name: str) -> str | None:
    value = getenv(name, "").strip()
    return value or None
