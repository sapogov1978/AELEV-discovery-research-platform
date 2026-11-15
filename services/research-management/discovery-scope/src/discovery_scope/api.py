"""Small owner-local HTTP API for scope configuration and inspection."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import urlsplit

from .auth import Authenticator, OidcAuthenticator, OperatorIdentity
from .storage import Repository, database_url

MAX_BODY = 4 * 1024 * 1024
OPERATOR_ROLE = "discovery.scope.operator"


def encode(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


class Handler(BaseHTTPRequestHandler):
    repository: Repository
    authenticator: Authenticator | None = None
    server_version = "AELEVDiscoveryScope/1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(
        self, status: int, value: object, *, headers: dict[str, str] | None = None
    ) -> None:
        body = encode(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, content in (headers or {}).items():
            self.send_header(name, content)
        self.end_headers()
        self.wfile.write(body)

    def _authorize(self) -> OperatorIdentity | None:
        try:
            return authorize(self.headers.get("Authorization", ""), self.authenticator)
        except AuthorizationError as error:
            headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
            self._send(error.status, {"error": error.code}, headers=headers)
            return None

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._send(200, {"status": "ok"})
            return
        if path == "/readyz":
            try:
                self.repository.verify_schema()
            except Exception:
                self._send(503, {"status": "not-ready"})
            else:
                self._send(200, {"status": "ready"})
            return
        if path == "/scope":
            if self._authorize() is None:
                return
            self._send(200, self.repository.snapshot())
            return
        if path == "/internal/statusz":
            self._send(200, self.repository.process_state())
            return
        if path == "/metrics":
            snapshot = self.repository.snapshot()
            body = (
                "# TYPE aelev_discovery_scope_entries gauge\n"
                f"aelev_discovery_scope_entries {snapshot['entry_count']}\n"
                "# TYPE aelev_discovery_scope_delivered_entries gauge\n"
                "aelev_discovery_scope_delivered_entries "
                f"{snapshot['delivered_entries']}\n"
                "# TYPE aelev_discovery_scope_outbox_pending gauge\n"
                "aelev_discovery_scope_outbox_pending "
                f"{snapshot['unpublished_events']}\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._send(404, {"error": "DSC_ROUTE_NOT_FOUND"})

    def do_PUT(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != "/scope":
            self._send(404, {"error": "DSC_ROUTE_NOT_FOUND"})
            return
        identity = self._authorize()
        if identity is None:
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length < 1 or length > MAX_BODY:
            self._send(413, {"error": "DSC_COMMAND_SIZE_INVALID"})
            return
        try:
            value = cast(object, json.loads(self.rfile.read(length)))
            result = self.repository.replace(
                value,
                actor_id=identity.subject,
                idempotency_key=self.headers.get("X-AELEV-Command-Id", ""),
            )
        except json.JSONDecodeError:
            self._send(400, {"error": "DSC_COMMAND_JSON_INVALID"})
        except ValueError as error:
            code = str(error)
            status = 409 if code.endswith("CONFLICT") else 400
            self._send(status, {"error": code})
        else:
            self._send(200, result)


class AuthorizationError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def authorize(
    authorization: str, authenticator: Authenticator | None
) -> OperatorIdentity:
    scheme, separator, token = authorization.partition(" ")
    if scheme != "Bearer" or separator != " " or not token:
        raise AuthorizationError(401, "DSC_BEARER_REQUIRED")
    if authenticator is None:
        raise AuthorizationError(503, "DSC_OIDC_UNAVAILABLE")
    try:
        identity = authenticator.authenticate(token)
    except ValueError:
        raise AuthorizationError(401, "DSC_BEARER_INVALID") from None
    if OPERATOR_ROLE not in identity.roles:
        raise AuthorizationError(403, "DSC_OPERATOR_FORBIDDEN")
    return identity


def serve() -> None:
    repository = Repository(database_url())
    repository.verify_schema()
    Handler.repository = repository
    Handler.authenticator = OidcAuthenticator(
        issuer=os.environ["AELEV_DSC_OIDC_ISSUER"],
        audience=os.environ["AELEV_DSC_OIDC_AUDIENCE"],
        jwks_url=os.environ["AELEV_DSC_OIDC_JWKS_URL"],
        ca_file=os.environ["AELEV_DSC_OIDC_CA_FILE"],
    )
    port = int(os.environ.get("AELEV_DSC_HTTP_PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
