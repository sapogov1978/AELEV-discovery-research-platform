"""HTTPX transport through the policy-enforcing public egress gateway."""

from __future__ import annotations

import base64
import os
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .health_heartbeat import operation, progress

_FORWARDED_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "authorization",
        "content-type",
        "if-modified-since",
        "if-none-match",
        "range",
        "user-agent",
    }
)


@dataclass(frozen=True, slots=True)
class GatewayConnection:
    """Validated identity-scoped connection to the infrastructure gateway."""

    url: str
    ca_path: str | None
    client_cert_path: str | None
    client_key_path: str | None
    timeout_seconds: float

    @classmethod
    def from_env(cls, *, timeout_seconds: float) -> GatewayConnection:
        url = os.getenv("AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL", "").strip()
        if not url:
            raise RuntimeError("regular egress gateway is required")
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
            raise RuntimeError("egress gateway URL is invalid")
        ca_path = _optional_env("AELEV_ZIS_EGRESS_GATEWAY_CA_PATH")
        cert_path = _optional_env("AELEV_ZIS_EGRESS_CLIENT_CERT_PATH")
        key_path = _optional_env("AELEV_ZIS_EGRESS_CLIENT_KEY_PATH")
        if (cert_path is None) != (key_path is None):
            raise RuntimeError("egress client certificate configuration is incomplete")
        if (
            parsed.scheme != "https"
            or ca_path is None
            or cert_path is None
            or key_path is None
        ):
            raise RuntimeError(
                "egress gateway requires mutual TLS in every environment"
            )
        return cls(
            url=url.rstrip("/"),
            ca_path=ca_path,
            client_cert_path=cert_path,
            client_key_path=key_path,
            timeout_seconds=timeout_seconds,
        )

    def client(self) -> httpx.Client:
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
        )


class _GatewayStream(httpx.SyncByteStream):
    def __init__(self, response: httpx.Response, client: httpx.Client) -> None:
        self._response = response
        self._client = client

    def __iter__(self) -> Iterator[bytes]:
        with operation("http"):
            for chunk in self._response.iter_raw():
                progress()
                yield chunk

    def close(self) -> None:
        self._response.close()
        self._client.close()


class GatewayTransport(httpx.BaseTransport):
    def __init__(
        self, *, connection: GatewayConnection, max_response_bytes: int
    ) -> None:
        self._connection = connection
        self._max_response_bytes = max_response_bytes

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        document = {
            "method": request.method,
            "url": str(request.url),
            "headers": {
                name: value
                for name, value in request.headers.items()
                if name.lower() in _FORWARDED_HEADERS
            },
            "body": base64.b64encode(request.read()).decode("ascii"),
            "max_bytes": self._max_response_bytes,
            # Range is a canonical partial download, never a prefix truncation.
            "truncate": False,
        }
        client = self._connection.client()
        try:
            with operation("http"):
                gateway_response = client.send(
                    client.build_request(
                        "POST", f"{self._connection.url}/v1/fetch", json=document
                    ),
                    stream=True,
                )
            if gateway_response.headers.get("x-aelev-egress-result") != "ALLOWED":
                gateway_response.read()
                raise httpx.ProxyError(
                    f"egress gateway rejected request: {gateway_response.text[:256]}",
                    request=request,
                )
            headers = httpx.Headers(gateway_response.headers)
            headers.pop("connection", None)
            headers.pop("transfer-encoding", None)
            upstream_length = headers.pop("x-aelev-upstream-content-length", None)
            if request.method == "HEAD" and upstream_length:
                headers["content-length"] = upstream_length
            return httpx.Response(
                gateway_response.status_code,
                headers=headers,
                stream=_GatewayStream(gateway_response, client),
                request=request,
            )
        except Exception:
            client.close()
            raise


def _optional_env(name: str) -> str | None:
    value = os.getenv(name, "").strip()
    return value or None
