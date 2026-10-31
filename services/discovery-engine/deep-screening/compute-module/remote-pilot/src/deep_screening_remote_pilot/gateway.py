"""Owner-local HTTP gateway for one exact Deep Screening remote pilot."""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Protocol, cast

from .configuration import Settings
from .contract import (
    MAX_REQUEST_BYTES,
    OWNER,
    TASK,
    ContractError,
    provider_payload,
    review_output,
    validate_owner_request,
    validate_provider_output,
)
from .provider import ProviderError

LOGGER = logging.getLogger("deep_screening.remote_pilot")


class Provider(Protocol):
    """Provider operations used by the gateway state machine."""

    def probe(self) -> None: ...

    def infer(self, payload: bytes) -> dict[str, object]: ...


class GatewayState:
    """Serialize provider readiness and inference without automatic retry."""

    def __init__(self, settings: Settings, provider: Provider) -> None:
        self.settings = settings
        self.provider = provider
        self._lock = threading.Lock()
        self._state = "STARTING"
        self._blocker: str | None = None
        self._last_probe = 0.0

    def status(self) -> dict[str, object]:
        """Return a fresh local observation, probing access at a bounded interval."""
        with self._lock:
            now = time.monotonic()
            if now - self._last_probe >= self.settings.probe_interval_seconds:
                self._probe(now)
            return self._status_value()

    def infer(self, value: object) -> dict[str, object]:
        """Validate, disclose, call once, and validate the exact owner result."""
        with self._lock:
            now = time.monotonic()
            if now - self._last_probe >= self.settings.probe_interval_seconds:
                self._probe(now)
            if self._state != "READY":
                raise ProviderError(self._blocker or "DSS_REMOTE_PROVIDER_NOT_READY")
            request_id, model_input = validate_owner_request(
                value, self.settings.release_digest
            )
            try:
                raw_output = self.provider.infer(
                    provider_payload(model_input, self.settings.max_output_tokens)
                )
                output = validate_provider_output(raw_output, model_input)
            except ProviderError as error:
                self._block(error.code)
                if error.ambiguous:
                    output = review_output(error.code)
                else:
                    raise
            except ContractError as error:
                self._block(str(error))
                output = review_output(str(error))
            else:
                self._state = "READY"
                self._blocker = None
            return {
                "schema_version": 1,
                "owner": OWNER,
                "task": TASK,
                "request_id": request_id,
                "release_digest": self.settings.release_digest,
                "output": output,
            }

    def force_probe(self) -> None:
        """Establish initial readiness before the server starts accepting traffic."""
        with self._lock:
            self._probe(time.monotonic())

    def _probe(self, now: float) -> None:
        self._last_probe = now
        try:
            self.provider.probe()
        except ProviderError as error:
            self._block(error.code)
        else:
            self._state = "READY"
            self._blocker = None

    def _block(self, code: str) -> None:
        self._state = "BLOCKED"
        self._blocker = code

    def _status_value(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "owner": OWNER,
            "task": TASK,
            "release_digest": self.settings.release_digest,
            "state": self._state,
            "blocker": self._blocker,
            "capabilities": ["INFERENCE", "REMOTE_PILOT"],
            "observed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }


class GatewayServer(HTTPServer):
    """Single-request server enforcing one provider call at a time."""

    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], gateway: GatewayState) -> None:
        self.gateway = gateway
        super().__init__(address, GatewayHandler)


class GatewayHandler(BaseHTTPRequestHandler):
    """Bounded JSON-only owner-local API."""

    server_version = "AELEVDeepScreeningRemotePilot/1"
    sys_version = ""

    def do_GET(self) -> None:
        if not self._authorized():
            return
        if self.path != "/v1/status":
            self._write(HTTPStatus.NOT_FOUND, {"error": "DSS_REMOTE_ROUTE_NOT_FOUND"})
            return
        self._write(HTTPStatus.OK, self._gateway().status())

    def do_POST(self) -> None:
        if not self._authorized():
            return
        if self.path != "/v1/infer":
            self._write(HTTPStatus.NOT_FOUND, {"error": "DSS_REMOTE_ROUTE_NOT_FOUND"})
            return
        if self.headers.get_content_type() != "application/json":
            self._write(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "DSS_REMOTE_CONTENT_TYPE_INVALID"},
            )
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 1 <= length <= MAX_REQUEST_BYTES:
            self._write(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "DSS_REMOTE_REQUEST_SIZE_INVALID"},
            )
            return
        body = self.rfile.read(length)
        try:
            value: object = json.loads(body)
            result = self._gateway().infer(value)
        except (UnicodeDecodeError, json.JSONDecodeError, ContractError) as error:
            self._write(
                HTTPStatus.BAD_REQUEST,
                {"error": str(error) or "DSS_REMOTE_REQUEST_INVALID"},
            )
            return
        except ProviderError as error:
            self._write(HTTPStatus.SERVICE_UNAVAILABLE, {"error": error.code})
            return
        self._write(HTTPStatus.OK, result)

    def log_message(self, format: str, *args: object) -> None:
        LOGGER.info(
            json.dumps(
                {
                    "event": "deep_screening_remote_pilot_http",
                    "message": format % args,
                },
                sort_keys=True,
            )
        )

    def _gateway(self) -> GatewayState:
        return cast(GatewayServer, self.server).gateway

    def _authorized(self) -> bool:
        settings = self._gateway().settings
        if settings.insecure_local:
            return True
        certificate = cast(ssl.SSLSocket, self.connection).getpeercert() or {}
        if not peer_allowed(certificate, settings.allowed_client_spiffe_id):
            self._write(
                HTTPStatus.FORBIDDEN,
                {"error": "DSS_REMOTE_CLIENT_IDENTITY_REJECTED"},
            )
            return False
        return True

    def _write(self, status: HTTPStatus, value: object) -> None:
        payload = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)


def server_context(settings: Settings) -> ssl.SSLContext:
    """Require a client certificate signed by the delivered owner CA."""
    context = ssl.create_default_context(
        ssl.Purpose.CLIENT_AUTH,
        cafile=str(settings.tls_root / "client-ca.crt"),
    )
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(
        str(settings.tls_root / "server.crt"),
        str(settings.tls_root / "server.key"),
    )
    return context


def peer_allowed(certificate: Mapping[str, object], expected: str | None) -> bool:
    """Accept exactly one URI SAN equal to the configured owner identity."""
    if expected is None:
        return False
    raw_names = certificate.get("subjectAltName", ())
    if not isinstance(raw_names, tuple | list):
        return False
    identities: list[str] = []
    for raw_item in cast(tuple[object, ...] | list[object], raw_names):
        if not isinstance(raw_item, tuple):
            continue
        item = cast(tuple[object, ...], raw_item)
        if len(item) != 2:
            continue
        kind, value = item
        if kind == "URI" and isinstance(value, str):
            identities.append(value)
    return identities == [expected]
