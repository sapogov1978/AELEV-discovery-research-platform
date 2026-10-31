"""Operator HTTP API and Swagger for the canonical policy owner."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2AuthorizationCodeBearer
from opentelemetry.sdk.trace import TracerProvider

from policy_management import heartbeat
from policy_management.auth import Authenticator, Identity
from policy_management.documentation import install_documentation
from policy_management.domain import (
    LocalizationCommand,
    PolicyDefinition,
    PolicyDraft,
    sha256,
)
from policy_management.observability import instrument_api
from policy_management.repository import ConflictError, Repository

API_VERSION = "0.2.0"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Track API event-loop liveness without probing its dependencies."""
    if os.environ.get("AELEV_PMS_HEALTH_ROLE") != "api":
        yield
        return
    task = asyncio.create_task(heartbeat.event_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def create_app(
    repository: Repository,
    *,
    authenticator: Authenticator | None,
    oidc_issuer: str,
    oidc_client_id: str,
    allowed_origins: tuple[str, ...] = (),
    telemetry_provider: TracerProvider | None = None,
) -> FastAPI:
    """Build the independently secured operator API."""
    app = FastAPI(
        title="DRP Policy Management Service",
        version=API_VERSION,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        description=(
            "Canonical policy versions and line-by-line localized policy documents."
        ),
        openapi_tags=[
            {
                "name": "default",
                "description": "Service status, liveness, and readiness.",
            },
            {"name": "policies", "description": "Operator policy lifecycle."},
            {"name": "localizations", "description": "Localized policy state."},
            {"name": "metrics", "description": "Prometheus metrics."},
        ],
    )
    install_documentation(app, issuer=oidc_issuer, client_id=oidc_client_id)
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )
    instrument_api(app, telemetry_provider)
    oauth2 = OAuth2AuthorizationCodeBearer(
        authorizationUrl=oidc_issuer.rstrip("/") + "/protocol/openid-connect/auth",
        tokenUrl=oidc_issuer.rstrip("/") + "/protocol/openid-connect/token",
        auto_error=False,
    )

    def identity(token: str | None = Depends(oauth2)) -> Identity:
        if authenticator is None:
            raise HTTPException(503, "OIDC authentication is not configured")
        if token is None:
            raise HTTPException(401, "bearer token required")
        try:
            return authenticator.authenticate(token)
        except ValueError as error:
            raise HTTPException(401, "invalid bearer token") from error

    def reader(current: Identity = Depends(identity)) -> Identity:
        if not {"policy.operator", "policy.admin"}.intersection(current.roles):
            raise HTTPException(403, "policy.operator role required")
        return current

    def administrator(current: Identity = Depends(identity)) -> Identity:
        if "policy.admin" not in current.roles:
            raise HTTPException(403, "policy.admin role required")
        return current

    @app.get("/healthz", tags=["default"], summary="Check process liveness")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["default"], summary="Check owned storage readiness")
    def ready() -> dict[str, str]:
        try:
            repository.ready()
        except Exception as error:
            raise HTTPException(503, "not ready") from error
        return {"status": "ready"}

    @app.get(
        "/status",
        tags=["default"],
        summary="Read service and operator API status",
    )
    def status() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "policy-management",
            "api_version": API_VERSION,
        }

    @app.get(
        "/policies",
        tags=["policies"],
        summary="List all preserved policy versions",
    )
    def policies(_identity: Identity = Depends(reader)) -> dict[str, object]:
        items = repository.policies()
        return {"items": items, "count": len(items)}

    @app.get(
        "/policies/{version}",
        tags=["policies"],
        summary="Read one exact policy version",
    )
    def policy(
        version: Annotated[
            int,
            Path(ge=1, description="Числовая редакция политики из GET /policies"),
        ],
        _identity: Identity = Depends(reader),
    ) -> dict[str, object]:
        try:
            return repository.policy(version)
        except KeyError as error:
            raise HTTPException(404, "policy not found") from error

    @app.post(
        "/policies",
        tags=["policies"],
        status_code=201,
        summary="Create an immutable draft policy version",
    )
    def create_policy(
        draft: PolicyDraft,
        current: Identity = Depends(administrator),
    ) -> dict[str, object]:
        try:
            return repository.create_policy(draft, actor=current.subject)
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error

    @app.put(
        "/policies/{version}",
        tags=["policies"],
        status_code=201,
        summary="Replace a draft by creating a new immutable version",
    )
    def replace_policy(
        version: Annotated[
            int,
            Path(ge=1, description="Числовая редакция политики из GET /policies"),
        ],
        definition: PolicyDefinition,
        current: Identity = Depends(administrator),
    ) -> dict[str, object]:
        try:
            return repository.replace_policy(version, definition, actor=current.subject)
        except KeyError as error:
            raise HTTPException(404, "policy not found") from error
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error

    @app.delete(
        "/policies/{version}",
        tags=["policies"],
        status_code=204,
        summary="Withdraw a draft while preserving its audit record",
    )
    def withdraw_policy(
        version: Annotated[
            int,
            Path(ge=1, description="Числовая редакция политики из GET /policies"),
        ],
        current: Identity = Depends(administrator),
    ) -> Response:
        try:
            repository.withdraw_policy(version, actor=current.subject)
        except KeyError as error:
            raise HTTPException(404, "policy not found") from error
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error
        return Response(status_code=204)

    @app.post(
        "/policies/{version}/activate",
        tags=["policies"],
        summary="Activate an eligible preserved policy version",
    )
    def activate_policy(
        version: Annotated[
            int,
            Path(ge=1, description="Числовая редакция политики из GET /policies"),
        ],
        current: Identity = Depends(administrator),
    ) -> dict[str, object]:
        try:
            return repository.activate(version, actor=current.subject)
        except KeyError as error:
            raise HTTPException(404, "policy not found") from error
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/localizations", tags=["localizations"])
    def localizations(_identity: Identity = Depends(reader)) -> dict[str, object]:
        items = repository.localizations()
        return {"items": items, "count": len(items)}

    @app.post(
        "/localizations",
        tags=["localizations"],
        status_code=202,
    )
    def request_localization(
        command: LocalizationCommand,
        current: Identity = Depends(reader),
    ) -> dict[str, object]:
        request_id = str(uuid.uuid4())
        try:
            return repository.request_localization(
                request_id=request_id,
                request_digest=sha256(command.target_language.encode()),
                target_language=command.target_language,
                requested_by="operator:" + current.subject,
                causation_id=request_id,
            )
        except KeyError as error:
            raise HTTPException(404, "active policy not found") from error
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error

    @app.post(
        "/localizations/{target_language}/retry",
        tags=["localizations"],
        status_code=202,
        summary="Request a fresh translation attempt",
    )
    def retry_localization(
        target_language: str,
        current: Identity = Depends(reader),
    ) -> dict[str, object]:
        command = LocalizationCommand(target_language=target_language)
        causation_id = str(uuid.uuid4())
        try:
            return repository.retry_localization(
                target_language=command.target_language,
                actor="operator:" + current.subject,
                causation_id=causation_id,
            )
        except KeyError as error:
            raise HTTPException(404, "active localization not found") from error
        except ConflictError as error:
            raise HTTPException(409, str(error)) from error

    @app.get(
        "/metrics",
        tags=["metrics"],
        response_class=Response,
        summary="Read Prometheus policy metrics",
    )
    def metrics() -> Response:
        values = repository.metrics()
        lines = [
            "# HELP aelev_pms_localizations Current localization records by state.",
            "# TYPE aelev_pms_localizations gauge",
        ]
        lines.extend(
            "aelev_pms_localizations"
            f'{{state="{state}"}} {values.get("LOCALIZATION_" + state, 0)}'
            for state in ("PENDING", "READY", "FAILED")
        )
        lines.extend(
            (
                "# HELP aelev_pms_policies Preserved policy versions by state.",
                "# TYPE aelev_pms_policies gauge",
            )
        )
        lines.extend(
            f'aelev_pms_policies{{state="{state}"}} {values.get("POLICY_" + state, 0)}'
            for state in ("DRAFT", "ACTIVE", "RETIRED", "SUPERSEDED", "WITHDRAWN")
        )
        lines.extend(
            (
                "# HELP aelev_pms_translation_lines Translation lines by state.",
                "# TYPE aelev_pms_translation_lines gauge",
            )
        )
        lines.extend(
            f'aelev_pms_translation_lines{{state="{state}"}} '
            f"{values.get('LINE_' + state, 0)}"
            for state in ("PENDING", "READY", "FAILED", "SUPERSEDED")
        )
        for key, name in (
            ("OUTBOX_PENDING", "aelev_pms_outbox_pending"),
            ("OUTBOX_OLDEST_AGE_SECONDS", "aelev_pms_outbox_oldest_age_seconds"),
            ("TRANSLATION_LINES_PENDING", "aelev_pms_translation_lines_pending"),
            (
                "LOCALIZATION_REQUESTS_PENDING",
                "aelev_pms_localization_requests_pending",
            ),
            ("LOCALIZATION_RETRIES_TOTAL", "aelev_pms_localization_retries_total"),
            (
                "TRANSLATION_LINE_FAILURES_TOTAL",
                "aelev_pms_translation_line_failures_total",
            ),
            (
                "TRANSLATION_EXECUTION_COUNT",
                "aelev_pms_translation_execution_seconds_count",
            ),
            (
                "TRANSLATION_EXECUTION_SUM_SECONDS",
                "aelev_pms_translation_execution_seconds_sum",
            ),
            (
                "TRANSLATION_EXECUTION_MAX_SECONDS",
                "aelev_pms_translation_execution_seconds_max",
            ),
            (
                "LOCALIZATION_PENDING_AGE_SECONDS",
                "aelev_pms_localization_pending_age_seconds",
            ),
        ):
            metric_type = "counter" if name.endswith("_total") else "gauge"
            help_text = {
                "aelev_pms_localization_pending_age_seconds": (
                    "Longest unfinished localization attempt in seconds since "
                    "its translation requests were durably created; includes "
                    "waiting and processing, excludes earlier attempts. "
                    "Zero when no localization is pending."
                ),
                "aelev_pms_outbox_oldest_age_seconds": (
                    "Longest pending event delivery in seconds since durable "
                    "outbox creation until acknowledged publication to Kafka. "
                    "Zero when no event is pending."
                ),
            }.get(name)
            if help_text is not None:
                lines.append(f"# HELP {name} {help_text}")
            lines.extend(
                (f"# TYPE {name} {metric_type}", f"{name} {values.get(key, 0)}")
            )
        return Response("\n".join(lines) + "\n", media_type="text/plain")

    return app
