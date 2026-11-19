"""Owner API for durable Deep Screening state and Process Control."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from urllib.parse import parse_qs, quote, unquote
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .auth import OidcAuthenticator, OperatorIdentity
from .compute_reconciliation import Reconciliation, ReconciliationConflict
from .intake_projection import AcceptanceProjection
from .model_connector import ModelConnector, platform_state
from .operator_network import api_tls_files
from .storage import Repository, database_url


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def compute_route(route: str) -> tuple[str, str | None, bool]:
    job, separator, tail = route.removeprefix("/jobs/").partition(
        "/compute-submissions"
    )
    job = unquote(job)
    if not separator or not job or "/" in job or len(job) > 160:
        raise ValueError("DSS_COMPUTE_RECONCILIATION_ROUTE_INVALID")
    if not tail:
        return job, None, False
    parts = tail.removeprefix("/").split("/")
    if len(parts) == 1 and parts[0] and tail.startswith("/"):
        return job, parts[0], False
    if (
        len(parts) == 2
        and parts[0]
        and parts[1] == "reconciliation"
        and tail.startswith("/")
    ):
        return job, parts[0], True
    raise ValueError("DSS_COMPUTE_RECONCILIATION_ROUTE_INVALID")


class Authenticator(Protocol):
    def authenticate(self, token: str) -> OperatorIdentity: ...


def operator_dry_run_job_ids(raw: str | None = None) -> frozenset[str]:
    """Return exact jobs admitted for non-persistent operator-form validation."""
    configured = (
        os.environ.get("AELEV_DSS_OPERATOR_DRY_RUN_JOB_IDS", "") if raw is None else raw
    )
    values = [value.strip() for value in configured.split(",") if value.strip()]
    if len(values) > 32:
        raise ValueError("DSS_OPERATOR_DRY_RUN_JOB_IDS_INVALID")
    for value in values:
        suffix = value.removeprefix("deep-screening-job:")
        if (
            len(suffix) != 64
            or value == suffix
            or any(character not in "0123456789abcdef" for character in suffix)
        ):
            raise ValueError("DSS_OPERATOR_DRY_RUN_JOB_IDS_INVALID")
    return frozenset(values)


def overview(
    projection: AcceptanceProjection | None = None,
    connector: ModelConnector | None = None,
    repository: Repository | None = None,
) -> dict[str, Any]:
    """Return one owner-consistent operational snapshot."""
    legacy = (projection or AcceptanceProjection()).snapshot()
    durable = repository.snapshot() if repository is not None else None
    model = (connector or ModelConnector.environment()).status()
    model_ready = model["state"] == "READY"
    worker_state = str(durable["worker_state"]) if durable else "PAUSED"
    blocker = None if model_ready else str(model["blocker"] or "DSS_MODEL_NOT_READY")
    processing_state = (
        "RUNNING"
        if worker_state == "RUNNING" and model_ready
        else "PAUSED" if worker_state == "PAUSED" and model_ready else "UNAVAILABLE"
    )
    snapshot_at = _now()
    dry_run_jobs = operator_dry_run_job_ids()
    items = durable["items"] if durable else legacy["items"]
    return {
        "schema_version": 1,
        "owner": "deep-screening",
        "snapshot_at": snapshot_at,
        "product_state": "OPERATIONAL" if durable else "IN_PROGRESS",
        "processing": {
            "state": processing_state,
            "requested": worker_state == "RUNNING",
            "command_available": model_ready or worker_state == "RUNNING",
            "blocker": blocker,
            "revision": int(durable["worker_revision"]) if durable else 0,
        },
        "input": {
            "contracts": [
                "AdvanceScreeningSiteAccepted",
                "UserResearchTargetAdmittedV2",
            ],
            "scope_mode": durable["scope_mode"] if durable else "INTERNET",
            "scope_revision": int(durable["scope_revision"]) if durable else 0,
            "queue_depth": int(durable["queue_depth"]) if durable else legacy["count"],
            "received": (
                int(durable["received"]) if durable else legacy["received_count"]
            ),
            "user_list_domains": (int(durable["user_list_domains"]) if durable else 0),
            "active": int(durable["active"]) if durable else 0,
            "review": int(durable["review"]) if durable else 0,
            "enrichment_pending": (
                int(durable["enrichment_pending"]) if durable else 0
            ),
            "technical_failures": int(durable["technical_failures"]) if durable else 0,
            "connected": durable is not None or legacy["connected"],
            "error": "" if durable is not None else legacy["error"],
            "items": [
                {
                    **item,
                    "operator_dry_run": item.get("job_id") in dry_run_jobs,
                }
                for item in items
            ],
        },
        "surface": {
            "sensor_candidates": int(durable["suitable"]) if durable else 0,
            "suitable": int(durable["suitable"]) if durable else 0,
            "unsuitable": int(durable["unsuitable"]) if durable else 0,
            "sections": int(durable["sections"]) if durable else 0,
            "pages": int(durable["pages"]) if durable else 0,
            "packages": int(durable["packages"]) if durable else 0,
        },
        "activity": {
            "completed_last_hour": int(durable["completed_hour"]) if durable else 0,
            "completed_last_24_hours": int(durable["completed_day"]) if durable else 0,
            "observed_at": snapshot_at,
        },
        "model": model,
        "gates": [
            {
                "id": "durable-input-consumer",
                "state": "ONLINE" if durable else "BLOCKED",
                "reason": "" if durable else "DSS_DATABASE_UNAVAILABLE",
            },
            {
                "id": "model-connector",
                "state": "ONLINE" if model_ready else "BLOCKED",
                "reason": blocker or "",
            },
            {
                "id": "surface-package-contract",
                "state": "ONLINE" if durable else "BLOCKED",
                "reason": "" if durable else "DSS_DATABASE_UNAVAILABLE",
            },
        ],
    }


def process_command(
    repository: Repository,
    connector: ModelConnector,
    command: dict[str, object],
    actor_id: str,
) -> dict[str, object]:
    action = str(command.get("action", ""))
    if action == "RESUME" and connector.status()["state"] != "READY":
        raise ValueError("DSS_MODEL_NOT_READY")
    return repository.command(
        "worker",
        action,
        int(cast(int, command.get("expected_revision", -1))),
        actor_id,
        str(command.get("rationale", "Операторская команда")),
    )


def model_status(connector: ModelConnector | None = None) -> dict[str, Any]:
    status = (connector or ModelConnector.environment()).status()
    return {
        "owner": "deep-screening",
        **status,
        "placement": "SEPARATE_COMPUTE_MODULE",
        "processing_active": False,
    }


def surfaces(repository: Repository | None = None) -> dict[str, Any]:
    items = repository.snapshot()["items"] if repository is not None else []
    return {
        "owner": "deep-screening",
        "snapshot_at": _now(),
        "items": items,
        "total": len(items),
        "coverage_known": 0,
        "coverage_unknown": 0,
    }


def metrics(
    projection: AcceptanceProjection | None = None,
    connector: ModelConnector | None = None,
    repository: Repository | None = None,
) -> str:
    snapshot = repository.snapshot() if repository is not None else None
    queue_depth = (
        int(snapshot["queue_depth"])
        if snapshot is not None
        else (projection or AcceptanceProjection()).snapshot()["count"]
    )
    model_ready = int(
        (connector or ModelConnector.environment()).status()["state"] == "READY"
    )
    processing = int(
        snapshot is not None and snapshot["worker_state"] == "RUNNING" and model_ready
    )
    packages = int(snapshot["packages"]) if snapshot is not None else 0
    locations = int(snapshot["locations"]) if snapshot is not None else 0
    sections = int(snapshot["sections"]) if snapshot is not None else 0
    pages = int(snapshot["pages"]) if snapshot is not None else 0
    enrichment_pending = (
        int(snapshot["enrichment_pending"]) if snapshot is not None else 0
    )
    return f"""# HELP aelev_deep_screening_build_info Static build identity.
# TYPE aelev_deep_screening_build_info gauge
aelev_deep_screening_build_info{{owner="deep-screening",state="OPERATIONAL"}} 1
# HELP aelev_deep_screening_processing_active Whether domain processing is active.
# TYPE aelev_deep_screening_processing_active gauge
aelev_deep_screening_processing_active {processing}
# HELP aelev_deep_screening_model_ready Whether the connected model module is ready.
# TYPE aelev_deep_screening_model_ready gauge
aelev_deep_screening_model_ready {model_ready}
# HELP aelev_deep_screening_queue_depth Accepted sites waiting for work.
# TYPE aelev_deep_screening_queue_depth gauge
aelev_deep_screening_queue_depth {queue_depth}
# HELP aelev_deep_screening_enrichment_pending Domains awaiting model enrichment.
# TYPE aelev_deep_screening_enrichment_pending gauge
aelev_deep_screening_enrichment_pending {enrichment_pending}
# HELP aelev_deep_screening_surface_locations Current discovered surface locations.
# TYPE aelev_deep_screening_surface_locations gauge
aelev_deep_screening_surface_locations {locations}
# HELP aelev_deep_screening_surface_sections Current discovered sections.
# TYPE aelev_deep_screening_surface_sections gauge
aelev_deep_screening_surface_sections {sections}
# HELP aelev_deep_screening_surface_pages Current discovered pages.
# TYPE aelev_deep_screening_surface_pages gauge
aelev_deep_screening_surface_pages {pages}
# HELP aelev_deep_screening_surface_packages_total Created sensor surface packages.
# TYPE aelev_deep_screening_surface_packages_total counter
aelev_deep_screening_surface_packages_total {packages}
"""


MAX_BODY = 1_048_576
BODY_TIMEOUT_SECONDS = 10.0


def response(status: int, value: object) -> Response:
    return Response(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(),
        status_code=status,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class AuthorizationError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status


def authorize(
    authorization: str, authenticator: Authenticator | None
) -> OperatorIdentity:
    scheme, separator, token = authorization.partition(" ")
    if scheme != "Bearer" or separator != " " or not token:
        raise AuthorizationError(401, "")
    if authenticator is None:
        raise AuthorizationError(503, "DSS_OIDC_UNAVAILABLE")
    try:
        identity = authenticator.authenticate(token)
    except ValueError:
        raise AuthorizationError(401, "") from None
    if "discovery.web.operator" not in identity.roles:
        raise AuthorizationError(403, "DSS_OPERATOR_FORBIDDEN")
    return identity


class CommandBodyError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status


async def command_body(request: Request) -> bytes:
    lengths = request.headers.getlist("content-length")
    if (
        len(lengths) != 1
        or not lengths[0].isascii()
        or not lengths[0].isdecimal()
        or "transfer-encoding" in request.headers
    ):
        raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID")
    try:
        length = int(lengths[0])
    except ValueError:
        raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID") from None
    if not 1 <= length <= MAX_BODY:
        raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID")
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                if len(body) + len(chunk) > length:
                    raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID")
                body.extend(chunk)
    except TimeoutError:
        raise CommandBodyError(408, "DSS_COMMAND_TIMEOUT") from None
    except ClientDisconnect:
        raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID") from None
    if len(body) != length:
        raise CommandBodyError(400, "DSS_COMMAND_SIZE_INVALID")
    return bytes(body)


def raw_route(request: Request) -> str:
    raw = request.scope.get("raw_path")
    return (
        raw.decode("latin-1").split("?", 1)[0]
        if isinstance(raw, bytes)
        else quote(request.url.path, safe="/")
    )


def create_app(
    repository: Repository | None = None,
    authenticator: Authenticator | None = None,
    *,
    projection: AcceptanceProjection | None = None,
    connector: ModelConnector | None = None,
) -> FastAPI:
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    projection = projection if projection is not None else AcceptanceProjection()
    connector = connector if connector is not None else ModelConnector.environment()

    def read(route: str, query_string: str, authorization: str) -> Response:
        if route == "/readyz":
            try:
                if repository is None:
                    raise RuntimeError("DSS_REPOSITORY_UNAVAILABLE")
                repository.verify_schema()
            except Exception:
                return response(503, {"status": "not-ready"})
            return response(200, {"status": "ready"})
        if route in {"/overview", "/model/status", "/surfaces"}:
            authorize(authorization, authenticator)
            if route == "/overview":
                return response(200, overview(projection, connector, repository))
            if route == "/model/status":
                return response(200, model_status(connector))
            return response(200, surfaces(repository))
        if route == "/compute-submissions":
            authorize(authorization, authenticator)
            if repository is None:
                return response(503, {"detail": "DSS_REPOSITORY_UNAVAILABLE"})
            try:
                query = parse_qs(query_string)
                if any(len(values) != 1 for values in query.values()):
                    raise ValueError("DSS_COMPUTE_RECONCILIATION_PAGE_INVALID")
                result = Reconciliation(repository.engine).queue(
                    offset=int(query.get("offset", ["0"])[0]),
                    limit=int(query.get("limit", ["25"])[0]),
                    state=query.get("state", ["PENDING"])[0],
                )
                return response(200, result)
            except (ValueError, TypeError):
                return response(
                    400, {"detail": "DSS_COMPUTE_RECONCILIATION_PAGE_INVALID"}
                )
        if route.startswith("/jobs/") and "/compute-submissions" in route:
            authorize(authorization, authenticator)
            if repository is None:
                return response(503, {"detail": "DSS_REPOSITORY_UNAVAILABLE"})
            try:
                job_id, submission_id, is_command = compute_route(route)
                if is_command:
                    return response(405, {"detail": "method not allowed"})
                reconciliation = Reconciliation(repository.engine)
                if submission_id is None:
                    query = parse_qs(query_string)
                    values = query.get("before_attempt")
                    before = None
                    if values is not None:
                        if len(values) != 1 or not values[0].isdigit():
                            raise ValueError(
                                "DSS_COMPUTE_RECONCILIATION_CURSOR_INVALID"
                            )
                        before = int(values[0])
                    result = reconciliation.list(job_id, before_attempt=before)
                else:
                    result = reconciliation.details(job_id, submission_id)
                return response(200, result)
            except KeyError:
                return response(404, {"detail": "DSS_COMPUTE_SUBMISSION_NOT_FOUND"})
            except ValueError as error:
                return response(400, {"detail": str(error)})
        if route == "/internal/modelz":
            return response(
                200,
                {
                    "owner": "deep-screening",
                    "state": platform_state(connector.status()),
                },
            )
        if route == "/metrics":
            return Response(
                metrics(projection, connector, repository).encode(),
                headers={
                    "Content-Type": "text/plain; version=0.0.4",
                    "Cache-Control": "no-store",
                },
            )
        return response(404, {"detail": "not found"})

    def write(
        route: str,
        command: dict[str, object],
        identity: OperatorIdentity,
        decision_key: str,
        reconciliation_key: str,
    ) -> Response:
        assert repository is not None
        try:
            if route == "/processes/worker/commands":
                result = process_command(
                    repository, connector, command, identity.subject
                )
            elif route.startswith("/jobs/") and "/compute-submissions" in route:
                job_id, submission_id, is_command = compute_route(route)
                if not is_command or submission_id is None:
                    return response(405, {"detail": "method not allowed"})
                result = Reconciliation(repository.engine).command(
                    job_id,
                    submission_id,
                    command,
                    actor=identity.subject,
                    command_id=reconciliation_key or str(uuid4()),
                )
            elif route.startswith("/jobs/") and route.endswith("/decision"):
                job_id = unquote(route[len("/jobs/") : -len("/decision")]).strip("/")
                if not job_id:
                    raise ValueError("DSS_OPERATOR_JOB_ID_INVALID")
                result = repository.operator_decide(
                    job_id,
                    command,
                    expected_revision=int(
                        cast(int, command.get("expected_revision", -1))
                    ),
                    actor_id=identity.subject,
                    idempotency_key=decision_key or str(uuid4()),
                    dry_run=job_id in operator_dry_run_job_ids(),
                )
            else:
                return response(405, {"detail": "not admitted"})
            return response(200, result)
        except KeyError:
            return response(404, {"detail": "DSS_JOB_NOT_FOUND"})
        except ReconciliationConflict as error:
            return response(409, {"detail": str(error)})
        except (ValueError, TypeError) as error:
            status = (
                409
                if str(error)
                in {
                    "DSS_PROCESS_REVISION_CONFLICT",
                    "DSS_OPERATOR_DECISION_CONFLICT",
                    "DSS_OPERATOR_IDEMPOTENCY_CONFLICT",
                    "DSS_COMPUTE_RECONCILIATION_REQUIRED",
                }
                else 400
            )
            return response(status, {"detail": str(error)})

    async def dispatch(request: Request) -> Response:
        route = raw_route(request)
        if request.method == "GET" and route == "/healthz":
            return response(200, {"status": "ok"})
        authorization = request.headers.get("Authorization", "")
        try:
            if request.method == "GET":
                return await run_in_threadpool(
                    read,
                    route,
                    request.scope["query_string"].decode("latin-1"),
                    authorization,
                )
            identity = await run_in_threadpool(authorize, authorization, authenticator)
            if repository is None:
                return response(405, {"detail": "not admitted"})
            try:
                loaded: object = json.loads(await command_body(request))
                if not isinstance(loaded, dict):
                    raise ValueError("DSS_COMMAND_INVALID")
            except CommandBodyError as error:
                reply = response(error.status, {"detail": str(error)})
                reply.headers["Connection"] = "close"
                return reply
            except (ValueError, UnicodeError) as error:
                return response(400, {"detail": str(error)})
            return await run_in_threadpool(
                write,
                route,
                cast(dict[str, object], loaded),
                identity,
                request.headers.get("X-AELEV-Command-Id", ""),
                request.headers.get("Idempotency-Key", ""),
            )
        except AuthorizationError as error:
            if error.status == 401:
                return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            return response(error.status, {"detail": str(error)})
        except SQLAlchemyError:
            return response(503, {"detail": "DSS_REPOSITORY_UNAVAILABLE"})

    app.add_api_route("/", dispatch, methods=["GET", "POST"])
    app.add_api_route("/{path:path}", dispatch, methods=["GET", "POST"])
    return app


def serve() -> None:
    certificate, key = api_tls_files()
    port = int(os.environ.get("AELEV_DSS_HTTP_PORT", "8080"))
    if not 1 <= port <= 65535:
        raise ValueError("DSS_HTTP_PORT_INVALID")
    configured = (
        os.environ.get("AELEV_DSS_DATABASE_URL_FILE")
        or os.environ.get("AELEV_DSS_DATABASE_URL")
        or os.environ.get("AELEV_DSS_DATABASE_PASSWORD_FILE")
    )
    repository = None
    projection = AcceptanceProjection()
    if configured:
        repository = Repository(database_url())
        repository.verify_schema()
    else:
        projection.fail("PostgreSQL is not configured")
    authenticator = OidcAuthenticator(
        issuer=os.environ["AELEV_DSS_OIDC_ISSUER"],
        audience=os.environ["AELEV_DSS_OIDC_AUDIENCE"],
        jwks_url=os.environ["AELEV_DSS_OIDC_JWKS_URL"],
        ca_file=os.environ["AELEV_DSS_OIDC_CA_FILE"],
    )
    uvicorn.run(
        create_app(repository, authenticator, projection=projection),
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
