"""Owner API for durable Deep Screening state and Process Control."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol, cast
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from .auth import OidcAuthenticator, OperatorIdentity
from .compute_reconciliation import Reconciliation, ReconciliationConflict
from .intake_projection import AcceptanceProjection
from .model_connector import ModelConnector, platform_state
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
        else "PAUSED"
        if worker_state == "PAUSED" and model_ready
        else "UNAVAILABLE"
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


class Handler(BaseHTTPRequestHandler):
    server_version = "AELEV-Deep-Screening/1.0"
    projection = AcceptanceProjection()
    connector = ModelConnector.environment()
    repository: Repository | None = None
    authenticator: Authenticator | None = None

    def _json(self, status: HTTPStatus, value: object) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _authorize(self) -> OperatorIdentity | None:
        authorization = self.headers.get("Authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if scheme != "Bearer" or separator != " " or not token:
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if self.authenticator is None:
            self._json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"detail": "DSS_OIDC_UNAVAILABLE"},
            )
            return None
        try:
            identity = self.authenticator.authenticate(token)
        except ValueError:
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if "discovery.web.operator" not in identity.roles:
            self._json(HTTPStatus.FORBIDDEN, {"detail": "DSS_OPERATOR_FORBIDDEN"})
            return None
        return identity

    def do_GET(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0]
        if route == "/healthz":
            self._json(HTTPStatus.OK, {"status": "ok"})
        elif route == "/readyz":
            self._json(HTTPStatus.OK, {"status": "ready"})
        elif route in {"/overview", "/model/status", "/surfaces"}:
            if self._authorize() is None:
                return
            if route == "/overview":
                self._json(
                    HTTPStatus.OK,
                    overview(self.projection, self.connector, self.repository),
                )
            elif route == "/model/status":
                self._json(HTTPStatus.OK, model_status(self.connector))
            else:
                self._json(HTTPStatus.OK, surfaces(self.repository))
        elif route == "/compute-submissions":
            if self._authorize() is None:
                return
            if self.repository is None:
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"detail": "DSS_REPOSITORY_UNAVAILABLE"},
                )
                return
            try:
                query = parse_qs(urlsplit(self.path).query)
                if any(len(values) != 1 for values in query.values()):
                    raise ValueError("DSS_COMPUTE_RECONCILIATION_PAGE_INVALID")
                offset = int(query.get("offset", ["0"])[0])
                limit = int(query.get("limit", ["25"])[0])
                state = query.get("state", ["PENDING"])[0]
                self._json(
                    HTTPStatus.OK,
                    Reconciliation(self.repository.engine).queue(
                        offset=offset, limit=limit, state=state
                    ),
                )
            except (ValueError, TypeError):
                self._json(
                    HTTPStatus.BAD_REQUEST,
                    {"detail": "DSS_COMPUTE_RECONCILIATION_PAGE_INVALID"},
                )
        elif route.startswith("/jobs/") and "/compute-submissions" in route:
            if self._authorize() is None:
                return
            if self.repository is None:
                self._json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"detail": "DSS_REPOSITORY_UNAVAILABLE"},
                )
                return
            try:
                job_id, submission_id, is_command = compute_route(route)
                if is_command:
                    self._json(
                        HTTPStatus.METHOD_NOT_ALLOWED, {"detail": "method not allowed"}
                    )
                    return
                reconciliation = Reconciliation(self.repository.engine)
                if submission_id is None:
                    query = parse_qs(urlsplit(self.path).query)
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
                self._json(HTTPStatus.OK, result)
            except KeyError:
                self._json(
                    HTTPStatus.NOT_FOUND, {"detail": "DSS_COMPUTE_SUBMISSION_NOT_FOUND"}
                )
            except ValueError as error:
                self._json(HTTPStatus.BAD_REQUEST, {"detail": str(error)})
        elif route == "/internal/modelz":
            self._json(
                HTTPStatus.OK,
                {
                    "owner": "deep-screening",
                    "state": platform_state(self.connector.status()),
                },
            )
        elif route == "/metrics":
            body = metrics(self.projection, self.connector, self.repository).encode()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0]
        identity = self._authorize()
        if identity is None:
            return
        if self.repository is None:
            self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"detail": "not admitted"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 1_048_576:
                raise ValueError("DSS_COMMAND_SIZE_INVALID")
            loaded: object = json.loads(self.rfile.read(length))
            if not isinstance(loaded, dict):
                raise ValueError("DSS_COMMAND_INVALID")
            command = cast(dict[str, object], loaded)
            if route == "/processes/worker/commands":
                result = process_command(
                    self.repository,
                    self.connector,
                    command,
                    identity.subject,
                )
            elif route.startswith("/jobs/") and "/compute-submissions" in route:
                job_id, submission_id, is_command = compute_route(route)
                if not is_command or submission_id is None:
                    self._json(
                        HTTPStatus.METHOD_NOT_ALLOWED, {"detail": "method not allowed"}
                    )
                    return
                result = Reconciliation(self.repository.engine).command(
                    job_id,
                    submission_id,
                    command,
                    actor=identity.subject,
                    command_id=self.headers.get("Idempotency-Key") or str(uuid4()),
                )
            elif route.startswith("/jobs/") and route.endswith("/decision"):
                job_id = unquote(route[len("/jobs/") : -len("/decision")]).strip("/")
                if not job_id:
                    raise ValueError("DSS_OPERATOR_JOB_ID_INVALID")
                idempotency_key = self.headers.get("X-AELEV-Command-Id") or str(uuid4())
                result = self.repository.operator_decide(
                    job_id,
                    command,
                    expected_revision=int(
                        cast(int, command.get("expected_revision", -1))
                    ),
                    actor_id=identity.subject,
                    idempotency_key=idempotency_key,
                    dry_run=job_id in operator_dry_run_job_ids(),
                )
            else:
                self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"detail": "not admitted"})
                return
            self._json(HTTPStatus.OK, result)
        except KeyError:
            self._json(HTTPStatus.NOT_FOUND, {"detail": "DSS_JOB_NOT_FOUND"})
        except ReconciliationConflict as error:
            self._json(HTTPStatus.CONFLICT, {"detail": str(error)})
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            status = (
                HTTPStatus.CONFLICT
                if str(error)
                in {
                    "DSS_PROCESS_REVISION_CONFLICT",
                    "DSS_OPERATOR_DECISION_CONFLICT",
                    "DSS_OPERATOR_IDEMPOTENCY_CONFLICT",
                    "DSS_COMPUTE_RECONCILIATION_REQUIRED",
                }
                else HTTPStatus.BAD_REQUEST
            )
            self._json(status, {"detail": str(error)})

    def log_message(self, format: str, *args: object) -> None:
        print(
            json.dumps(
                {"event": "deep_screening_http", "message": format % args},
                ensure_ascii=False,
            ),
            flush=True,
        )


def serve() -> None:
    port = int(os.environ.get("AELEV_DSS_HTTP_PORT", "8080"))
    if not 1 <= port <= 65535:
        raise ValueError("DSS_HTTP_PORT_INVALID")
    configured = (
        os.environ.get("AELEV_DSS_DATABASE_URL_FILE")
        or os.environ.get("AELEV_DSS_DATABASE_URL")
        or os.environ.get("AELEV_DSS_DATABASE_PASSWORD_FILE")
    )
    if configured:
        Handler.repository = Repository(database_url())
        Handler.repository.verify_schema()
    else:
        Handler.projection.fail("PostgreSQL is not configured")
    Handler.authenticator = OidcAuthenticator(
        issuer=os.environ["AELEV_DSS_OIDC_ISSUER"],
        audience=os.environ["AELEV_DSS_OIDC_AUDIENCE"],
        jwks_url=os.environ["AELEV_DSS_OIDC_JWKS_URL"],
        ca_file=os.environ["AELEV_DSS_OIDC_CA_FILE"],
    )
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()
