"""Bounded owner ASGI API; domain commands and storage remain with this owner."""

from __future__ import annotations

import asyncio
import json
import os
from typing import cast
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .auth import Authenticator, OidcAuthenticator, OperatorIdentity
from .operator_network import api_tls_files
from .storage import Repository, database_url

MAX_BODY = 4 * 1024 * 1024
BODY_TIMEOUT_SECONDS = 10.0
OPERATOR_ROLE = "discovery.scope.operator"


def encode(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def response(
    status: int, value: object, *, headers: dict[str, str] | None = None
) -> Response:
    return Response(
        content=encode(value),
        status_code=status,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            **(headers or {}),
        },
    )


def raw_route(request: Request) -> str:
    raw = request.scope.get("raw_path")
    if isinstance(raw, bytes):
        return raw.decode("latin-1").split("?", 1)[0]
    return quote(request.url.path, safe="/")


class CommandBodyError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


async def command_body(request: Request) -> bytes:
    values = request.headers.getlist("content-length")
    if (
        len(values) != 1
        or not values[0].isascii()
        or not values[0].isdecimal()
        or "transfer-encoding" in request.headers
    ):
        raise CommandBodyError(413, "DSC_COMMAND_SIZE_INVALID")
    try:
        length = int(values[0])
    except ValueError:
        raise CommandBodyError(413, "DSC_COMMAND_SIZE_INVALID") from None
    if not 1 <= length <= MAX_BODY:
        raise CommandBodyError(413, "DSC_COMMAND_SIZE_INVALID")
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                if len(body) + len(chunk) > length:
                    raise CommandBodyError(413, "DSC_COMMAND_SIZE_INVALID")
                body.extend(chunk)
    except TimeoutError:
        raise CommandBodyError(408, "DSC_COMMAND_TIMEOUT") from None
    except ClientDisconnect:
        raise CommandBodyError(400, "DSC_COMMAND_JSON_INVALID") from None
    if len(body) != length:
        raise CommandBodyError(413, "DSC_COMMAND_SIZE_INVALID")
    return bytes(body)


def create_app(
    repository: Repository, authenticator: Authenticator | None = None
) -> FastAPI:
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )

    def read(path: str, authorization: str) -> Response:
        if path == "/readyz":
            try:
                repository.verify_schema()
            except Exception:
                return response(503, {"status": "not-ready"})
            return response(200, {"status": "ready"})
        if path == "/scope":
            authorize(authorization, authenticator)
            return response(200, repository.snapshot())
        if path == "/internal/statusz":
            return response(200, repository.process_state())
        if path == "/metrics":
            snapshot = repository.snapshot()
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
            return Response(
                content=body, headers={"Content-Type": "text/plain; version=0.0.4"}
            )
        return response(404, {"error": "DSC_ROUTE_NOT_FOUND"})

    async def dispatch(request: Request) -> Response:
        path = raw_route(request)
        authorization = request.headers.get("Authorization", "")
        if request.method == "GET" and path == "/healthz":
            return response(200, {"status": "ok"})
        try:
            if request.method == "GET":
                return await run_in_threadpool(read, path, authorization)
            if path != "/scope":
                return response(404, {"error": "DSC_ROUTE_NOT_FOUND"})
            identity = await run_in_threadpool(authorize, authorization, authenticator)
            try:
                value = cast(object, json.loads(await command_body(request)))
            except CommandBodyError as error:
                return response(
                    error.status, {"error": error.code}, headers={"Connection": "close"}
                )
            except (json.JSONDecodeError, UnicodeError):
                return response(400, {"error": "DSC_COMMAND_JSON_INVALID"})
            try:
                result = await run_in_threadpool(
                    repository.replace,
                    value,
                    actor_id=identity.subject,
                    idempotency_key=request.headers.get("X-AELEV-Command-Id", ""),
                )
            except ValueError as error:
                code = str(error)
                return response(
                    409 if code.endswith("CONFLICT") else 400, {"error": code}
                )
            return response(200, result)
        except AuthorizationError as error:
            return response(
                error.status,
                {"error": error.code},
                headers={"WWW-Authenticate": "Bearer"} if error.status == 401 else None,
            )
        except SQLAlchemyError:
            return response(503, {"error": "DSC_STORAGE_UNAVAILABLE"})

    app.add_api_route("/{path:path}", dispatch, methods=["GET", "PUT"])
    return app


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
    certificate, key = api_tls_files()
    port = int(os.environ.get("AELEV_DSC_HTTP_PORT", "8080"))
    if not 1 <= port <= 65535:
        raise ValueError("DSC_HTTP_PORT_INVALID")
    repository = Repository(database_url())
    repository.verify_schema()
    authenticator = OidcAuthenticator(
        issuer=os.environ["AELEV_DSC_OIDC_ISSUER"],
        audience=os.environ["AELEV_DSC_OIDC_AUDIENCE"],
        jwks_url=os.environ["AELEV_DSC_OIDC_JWKS_URL"],
        ca_file=os.environ["AELEV_DSC_OIDC_CA_FILE"],
    )
    uvicorn.run(
        create_app(repository, authenticator),
        host="0.0.0.0",
        port=port,
        ssl_certfile=certificate,
        ssl_keyfile=key,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        limit_concurrency=128,
        backlog=128,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=30,
    )
