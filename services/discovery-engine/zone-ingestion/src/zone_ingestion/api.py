"""Human-readable administrative API owned by Zone Ingestion."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from aelev_runtime.process_api import register_process_routes
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2AuthorizationCodeBearer
from prometheus_client import CollectorRegistry, Gauge, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response, StreamingResponse

from . import health_heartbeat as heartbeat
from .auth import OidcAuthenticator
from .documentation import install_documentation
from .kafka_topics import TopicInspectionError, TopicInspector
from .repository import ZoneRepository

LOGGER = logging.getLogger(__name__)


class ZoneCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["ENABLE", "DISABLE"]


class GrantCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_at: datetime
    minimum_interval_seconds: int = Field(default=86_400, ge=86_400)


class AcquisitionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=2000)


class RunControlCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=2000)


class KafkaPartitionState(BaseModel):
    partition: int
    leader: int
    replicas: list[int]
    in_sync_replicas: list[int]
    low_watermark: int
    high_watermark: int
    message_count: int


class OwnedKafkaTopic(BaseModel):
    name: str
    event_type: str
    purpose: str
    available: bool
    partition_count: int
    replication_factor: int
    message_count: int
    configuration: dict[str, str]
    partitions: list[KafkaPartitionState]


class OwnedKafkaTopics(BaseModel):
    owner: str
    topics: list[OwnedKafkaTopic]
    observed_at: datetime


class KafkaMessageView(BaseModel):
    partition: int
    offset: int
    timestamp_type: int
    timestamp: datetime | None
    key: str | None
    size_bytes: int
    event: dict[str, Any]
    payload: dict[str, Any] | None = None


class KafkaMessages(BaseModel):
    topic: str
    event_type: str
    partition: int
    low_watermark: int
    high_watermark: int
    requested_offset: int
    next_offset: int
    messages: list[KafkaMessageView]
    observed_at: datetime


def create_api(
    repository: ZoneRepository,
    *,
    topic_inspector: TopicInspector | None = None,
    authenticator: OidcAuthenticator | None,
    oidc_issuer: str,
    oidc_client_id: str,
    allowed_origins: tuple[str, ...] = (),
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_api: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(heartbeat.event_loop())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    api = FastAPI(
        lifespan=lifespan,
        title="DRP Zone Ingestion",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        description=(
            "IANA/CZDS zone catalogue, grants, revisions, and acquisition control."
        ),
        openapi_tags=[
            {
                "name": "default",
                "description": "Service liveness and readiness.",
            },
            {
                "name": "zones",
                "description": (
                    "Zone catalogue, grants, revisions, and acquisition control."
                ),
            },
            {
                "name": "runs",
                "description": "Acquisition and synchronization runs.",
            },
            {
                "name": "processes",
                "description": (
                    "Logical work-role control and worker process observations."
                ),
            },
            {
                "name": "publication",
                "description": (
                    "Owner-outbox publication state before Kafka inspection."
                ),
            },
            {
                "name": "topics",
                "description": (
                    "Read-only inspection of the three Kafka topics owned by "
                    "Zone Ingestion."
                ),
            },
            {
                "name": "metrics",
                "description": "Prometheus metrics owned by Zone Ingestion.",
            },
        ],
    )
    install_documentation(api, issuer=oidc_issuer, client_id=oidc_client_id)
    if allowed_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        )
    oauth2 = OAuth2AuthorizationCodeBearer(
        authorizationUrl=f"{oidc_issuer}/protocol/openid-connect/auth",
        tokenUrl=f"{oidc_issuer}/protocol/openid-connect/token",
        auto_error=False,
    )

    def operator(token: Annotated[str | None, Depends(oauth2)]) -> str:
        if authenticator is None:
            raise HTTPException(503, "OIDC authentication is not configured")
        if token is None:
            raise HTTPException(401, "bearer token required")
        try:
            identity = authenticator.authenticate(token)
        except ValueError as error:
            raise HTTPException(401, str(error)) from error
        if "discovery.zone.operator" not in identity.roles:
            raise HTTPException(403, "operator lacks discovery.zone.operator role")
        return identity.subject

    def operator_command_id(request: Request) -> str:
        supplied = request.headers.get("Idempotency-Key")
        if supplied is None:
            return str(uuid.uuid4())
        if not supplied or len(supplied) > 160:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Idempotency-Key must contain between 1 and 160 characters",
            )
        return supplied

    register_process_routes(
        api,
        repository.processes,
        operator,
        tag="processes",
        idempotency_key_dependency=operator_command_id,
    )

    @api.get(
        "/publication",
        dependencies=[Depends(operator)],
        tags=["publication"],
    )
    def publication() -> dict[str, object]:
        return repository.publication_statistics()

    def require_topic_inspector() -> TopicInspector:
        if topic_inspector is None:
            raise HTTPException(503, "Kafka topic inspection is not configured")
        return topic_inspector

    @api.get(
        "/topics",
        dependencies=[Depends(operator)],
        tags=["topics"],
        response_model=OwnedKafkaTopics,
        summary="List owned Kafka topics and their physical state",
    )
    def topics() -> dict[str, object]:
        try:
            return require_topic_inspector().topics()
        except TopicInspectionError as error:
            LOGGER.exception("Kafka topic listing failed")
            raise HTTPException(503, str(error)) from error

    @api.get(
        "/topics/{topic_name}/messages",
        dependencies=[Depends(operator)],
        tags=["topics"],
        response_model=KafkaMessages,
        response_model_exclude_none=True,
        summary="Read a bounded page from one owned topic partition",
        description=(
            "Reads committed Kafka messages without subscribing to a consumer group or "
            "committing offsets. Without offset, returns the latest messages in the "
            "selected partition. Full payload is allowed only with limit=1."
        ),
    )
    def topic_messages(
        topic_name: str,
        partition: int = Query(ge=0, description="Kafka partition from GET /topics."),
        offset: int | None = Query(
            default=None,
            ge=0,
            description="First offset; omit to read the latest messages.",
        ),
        limit: int = Query(default=10, ge=1, le=10),
        include_payload: bool = Query(
            default=False,
            description="Return the full CloudEvent; requires limit=1.",
        ),
    ) -> dict[str, object]:
        try:
            return require_topic_inspector().messages(
                topic_name,
                partition=partition,
                offset=offset,
                limit=limit,
                include_payload=include_payload,
            )
        except KeyError as error:
            raise HTTPException(404, "topic is not owned by Zone Ingestion") from error
        except IndexError as error:
            raise HTTPException(404, "topic partition was not found") from error
        except ValueError as error:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)
            ) from error
        except TopicInspectionError as error:
            LOGGER.exception("Kafka topic message read failed")
            raise HTTPException(503, str(error)) from error

    @api.get("/healthz", tags=["default"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/readyz", tags=["default"])
    def ready() -> dict[str, str]:
        try:
            repository.list_zones(limit=1)
        except Exception as error:
            raise HTTPException(503, "database is unavailable") from error
        return {"status": "ready"}

    @api.get("/metrics", tags=["metrics"])
    def metrics() -> Response:
        snapshot = repository.metrics_snapshot()
        registry = CollectorRegistry()
        catalog = Gauge(
            "aelev_zone_ingestion_catalog_zones",
            "Zones in the latest IANA catalogue materialization.",
            registry=registry,
        )
        enabled = Gauge(
            "aelev_zone_ingestion_enabled_zones",
            "Zones enabled by local policy.",
            registry=registry,
        )
        grants = Gauge(
            "aelev_zone_ingestion_active_grants",
            "Currently active CZDS grants.",
            registry=registry,
        )
        pending = Gauge(
            "aelev_zone_ingestion_outbox_pending",
            "Domain delta batches waiting for Kafka publication.",
            registry=registry,
        )
        oldest_pending = Gauge(
            "aelev_zone_ingestion_outbox_oldest_age_seconds",
            "Age of the oldest Kafka outbox event awaiting publication.",
            registry=registry,
        )
        processed_zones = Gauge(
            "aelev_zone_ingestion_processed_zones",
            "Zones with a successfully processed CZDS zone file.",
            registry=registry,
        )
        authoritative_delegations = Gauge(
            "aelev_zone_ingestion_authoritative_delegations",
            "Direct delegations in the latest successfully processed zone files.",
            registry=registry,
        )
        last_processed = Gauge(
            "aelev_zone_ingestion_last_processed_timestamp_seconds",
            "Latest successful zone-file processing time as a Unix timestamp.",
            registry=registry,
        )
        last_published = Gauge(
            "aelev_zone_ingestion_last_published_timestamp_seconds",
            "Latest fully published zone revision time as a Unix timestamp.",
            registry=registry,
        )
        changes = Gauge(
            "aelev_zone_ingestion_delegation_changes",
            "Persisted delegation changes by type across all revisions.",
            labelnames=("change",),
            registry=registry,
        )
        revisions = Gauge(
            "aelev_zone_ingestion_revisions",
            "Zone revisions by state.",
            labelnames=("state",),
            registry=registry,
        )
        catalog.set(float(snapshot["catalog_zones"]))
        enabled.set(float(snapshot["enabled_zones"]))
        grants.set(float(snapshot["active_grants"]))
        pending.set(float(snapshot["pending_outbox"]))
        oldest_pending.set(float(snapshot["outbox_oldest_age_seconds"]))
        processed_zones.set(float(snapshot["processed_zones"]))
        authoritative_delegations.set(float(snapshot["authoritative_delegations"]))
        last_processed.set(float(snapshot["last_processed_timestamp_seconds"]))
        last_published.set(float(snapshot["last_published_timestamp_seconds"]))
        for change_type, count in snapshot["delegation_changes"].items():
            changes.labels(change=change_type).set(float(count))
        for revision_state, count in snapshot["revision_states"].items():
            revisions.labels(state=revision_state).set(float(count))
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @api.get("/zones", tags=["zones"])
    def zones(
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        items = repository.list_zones(limit=limit, offset=offset)
        return {
            "summary": f"Показано зон: {len(items)}",
            "items": items,
            "next_offset": offset + len(items),
        }

    @api.get("/zones/{zone_name}", tags=["zones"])
    def zone(zone_name: str) -> dict[str, object]:
        try:
            return repository.zone(zone_name.lower().rstrip("."))
        except KeyError as error:
            raise HTTPException(
                404, "zone is absent from the IANA catalogue"
            ) from error

    @api.get("/zones/{zone_name}/revisions", tags=["zones"])
    def revisions(
        zone_name: str,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        normalized = zone_name.lower().rstrip(".")
        items = repository.list_revisions(
            zone_name=normalized, limit=limit, offset=offset
        )
        return {
            "summary": f"Ревизий зоны {normalized}: {len(items)}",
            "items": items,
            "next_offset": offset + len(items),
        }

    @api.get("/zones/{zone_name}/revisions/{revision_id}", tags=["zones"])
    def revision(zone_name: str, revision_id: str) -> dict[str, object]:
        try:
            result = repository.revision_details(revision_id)
        except KeyError as error:
            raise HTTPException(404, "zone revision was not found") from error
        if result["zone_name"] != zone_name.lower().rstrip("."):
            raise HTTPException(404, "zone revision was not found")
        return result

    @api.get("/runs", tags=["runs"])
    def runs(
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        items = repository.list_revisions(limit=limit, offset=offset)
        requests = repository.list_acquisition_requests(limit=limit, offset=offset)
        sync_runs = repository.list_sync_runs(limit=limit)
        return {
            "summary": (
                f"Ревизий: {len(items)}, команд получения: {len(requests)}, "
                f"фоновых запусков: {len(sync_runs)}"
            ),
            "items": items,
            "acquisition_requests": requests,
            "sync_runs": sync_runs,
            "next_offset": offset + len(items),
        }

    @api.get("/runs/{run_id}", tags=["runs"])
    def run(run_id: str) -> dict[str, object]:
        try:
            return repository.revision_details(run_id)
        except KeyError as error:
            raise HTTPException(404, "zone operation was not found") from error

    @api.get("/events", include_in_schema=False)
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            cursor = datetime.now(UTC)
            while not await request.is_disconnected():
                items = await asyncio.to_thread(repository.state_events, after=cursor)
                for item in items:
                    recorded_at = item["recorded_at"]
                    if isinstance(recorded_at, datetime):
                        cursor = max(cursor, recorded_at)
                    encoded = json.dumps(item, default=str, separators=(",", ":"))
                    yield f"event: state\ndata: {encoded}\n\n"
                if not items:
                    yield ": keepalive\n\n"
                await asyncio.sleep(2)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @api.post("/zones/{zone_name}/state", tags=["zones"])
    def change_zone(
        zone_name: str,
        command: ZoneCommand,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        normalized = zone_name.lower().rstrip(".")
        enabled = command.action == "ENABLE"
        try:
            return repository.command_set_zone_enabled(
                idempotency_key=idempotency_key,
                actor_id=actor,
                zone_name=normalized,
                enabled=enabled,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @api.put("/zones/{zone_name}/grant", tags=["zones"])
    def put_grant(
        zone_name: str,
        command: GrantCommand,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        normalized = zone_name.lower().rstrip(".")
        try:
            return repository.command_put_grant(
                idempotency_key=idempotency_key,
                actor_id=actor,
                zone_name=normalized,
                expires_at=command.expires_at,
                minimum_interval_seconds=command.minimum_interval_seconds,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    def request_zone_operation(
        zone_name: str,
        *,
        request_kind: str,
        command: AcquisitionCommand | None,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        try:
            return repository.command_request_acquisition(
                idempotency_key=idempotency_key,
                actor_id=actor,
                zone_name=zone_name.lower().rstrip("."),
                request_kind=request_kind,
                operator_comment=command.comment if command is not None else None,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @api.post("/zones/{zone_name}/refresh-access", tags=["zones"])
    def refresh_access(
        zone_name: str,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
        command: AcquisitionCommand | None = None,
    ) -> dict[str, object]:
        return request_zone_operation(
            zone_name,
            request_kind="REFRESH_ACCESS",
            command=command,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    @api.post("/zones/{zone_name}/acquisitions", tags=["zones"])
    def request_acquisition(
        zone_name: str,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
        command: AcquisitionCommand | None = None,
    ) -> dict[str, object]:
        return request_zone_operation(
            zone_name,
            request_kind="ACQUIRE",
            command=command,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    def control_run(
        run_id: str,
        *,
        action: str,
        command: RunControlCommand | None,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        try:
            return repository.command_control_revision(
                idempotency_key=idempotency_key,
                actor_id=actor,
                revision_id=run_id,
                action=action,
                reason=command.reason if command is not None else None,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @api.post("/runs/{run_id}/pause", tags=["runs"])
    def pause_run(
        run_id: str,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
        command: RunControlCommand | None = None,
    ) -> dict[str, object]:
        return control_run(
            run_id,
            action="PAUSE",
            command=command,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    @api.post("/runs/{run_id}/resume", tags=["runs"])
    def resume_run(
        run_id: str,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
        command: RunControlCommand | None = None,
    ) -> dict[str, object]:
        return control_run(
            run_id,
            action="RESUME",
            command=command,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    @api.post("/runs/{run_id}/cancel", tags=["runs"])
    def cancel_run(
        run_id: str,
        command: RunControlCommand,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        return control_run(
            run_id,
            action="CANCEL",
            command=command,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    return api
