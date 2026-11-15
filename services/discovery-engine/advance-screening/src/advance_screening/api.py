"""Owned operator API; execution and delivery run in independent processes."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from time import monotonic
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

from aelev_delivery.journal import DeliveryJournal
from aelev_delivery.read_projection import PostgresSnapshotStore
from aelev_delivery.snapshot import DeliverySnapshot, SnapshotUnavailable
from aelev_runtime.process_api import register_process_routes
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from .auth import OperatorIdentity
from .compute_reconciliation import Reconciliation, ReconciliationConflict
from .compute_status import status as compute_status
from .delivery import resolve_recipients
from .documentation import install_documentation
from .egress_access import access_metrics, combined_status
from .health import publish as publish_health
from .health import withdraw as withdraw_health
from .model_input import model_request
from .operational_metrics import observe, render
from .publication import publication_status
from .repository import ROLES, Repository
from .review import OperatorReview, ReviewConflict
from .sql_certificate import metrics as sql_certificate_metrics
from .sql_certificate import status as sql_certificate_status
from .telemetry_certificates import metrics as telemetry_certificate_metrics
from .telemetry_certificates import status as telemetry_certificate_status


class OperatorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["ACCEPT", "REJECT"]
    reason: Literal["SUBJECT_MATCH", "SUBJECT_MISMATCH", "TECHNICAL", "LEGAL"]
    expected_attempt: int = Field(ge=0)
    comment: str = Field(default="", max_length=2000)


class ComputeReconciliationCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["RETRY", "ABANDON"]
    expected_job_version: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    expected_submission_version: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    rationale: str = Field(min_length=1, max_length=1000)


class Authenticator(Protocol):
    def authenticate(self, token: str) -> OperatorIdentity: ...


def model_component_state(model: dict[str, Any]) -> str:
    """Map the owned model projection to the technical presentation contract."""
    if model.get("status") in {"ADMITTED", "NOT_ADMITTED"}:
        return "ONLINE"
    blocker = model.get("blocker")
    if model.get("status") == "MISSING" or blocker in {
        "ASC_COMPUTE_NOT_CONFIGURED",
        "ASC_COMPUTE_STOPPED",
    }:
        return "OFFLINE"
    return "UNKNOWN"


def _command_id(request: Request, *, max_length: int) -> str:
    """Generate an audited key; retain hidden compatibility for saved retries."""
    supplied = request.headers.get("Idempotency-Key")
    if supplied is None:
        return str(uuid4())
    if not supplied or len(supplied) > max_length:
        raise HTTPException(
            422, f"Idempotency-Key must contain between 1 and {max_length} characters"
        )
    return supplied


def operator_command_id(request: Request) -> str:
    return _command_id(request, max_length=160)


def process_command_id(request: Request) -> str:
    return _command_id(request, max_length=200)


def _describe_process_command(api: FastAPI) -> None:
    descriptions = {
        "consumer": "приём входящих заданий из Kafka",
        "worker": "модельная обработка очереди сайтов",
        "outbox": "публикация подготовленных результатов в Kafka",
        "durable-delivery": "доставка и подтверждения прежних адресных сообщений",
    }
    role_list = "\n".join(f"- `{role}` — {descriptions[role]}." for role in ROLES)
    route = next(
        route
        for route in api.routes
        if isinstance(route, APIRoute)
        and route.path == "/processes/{role}/commands"
        and route.methods is not None
        and "POST" in route.methods
    )
    route.summary = "Управлять фоновым процессом Advance Screening"
    route.description = (
        "`role` — имя фонового процесса, не роль пользователя и не действие.\n\n"
        + role_list
        + "\n\n`PAUSE` и `RESUME` передаются в `action` вместе с текущей "
        "`expected_revision` и причиной `rationale`. `RESET` не поддерживается. "
        "Команда worker не останавливает приём и публикацию. "
        "Технический ключ создаёт backend; вводить заголовок не требуется."
    )
    parameter = next(p for p in route.dependant.path_params if p.name == "role")
    parameter.field_info.description = (
        "Имя управляемого фонового процесса (не роль пользователя). "
        "Допустимые значения:\n\n" + role_list
    )


async def api_heartbeat(worker_id: str) -> None:
    """Confirm event-loop progress independently from dependency readiness."""
    while True:
        publish_health("api", worker_id, monotonic())
        await asyncio.sleep(5)


def create_app(
    repository: Repository,
    authenticator: Authenticator,
    *,
    issuer: str,
    client_id: str,
) -> FastAPI:
    snapshot: DeliverySnapshot | None = None
    metrics_snapshot: DeliverySnapshot | None = None

    @asynccontextmanager
    async def lifespan(_api: FastAPI) -> AsyncGenerator[None]:
        nonlocal snapshot, metrics_snapshot
        repository.verify_schema()
        snapshot = DeliverySnapshot(
            DeliveryJournal(
                repository.engine,
                repository.owner,
                resolve_recipients=resolve_recipients,
            ).statistics,
            store=PostgresSnapshotStore(
                repository.engine, repository.owner + ":delivery:v1"
            ),
        )
        snapshot.warm()
        metrics_snapshot = DeliverySnapshot(lambda: observe(repository), ttl_seconds=15)
        metrics_snapshot.warm()
        worker_id = str(uuid4())
        liveness = asyncio.create_task(api_heartbeat(worker_id))
        try:
            await asyncio.sleep(0)
            yield
        finally:
            liveness.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await liveness
            finally:
                withdraw_health("api", worker_id)
                snapshot.close()
                metrics_snapshot.close()
                repository.close()

    api = FastAPI(
        title="DRP Advance Screening",
        version="0.1.0",
        description=(
            "Собственные очереди, обработка и устойчивая доставка Advance Screening."
        ),
        openapi_tags=[
            {
                "name": "Задания",
                "description": "Очередь, материалы и решения по заданиям.",
            },
            {
                "name": "Архив",
                "description": (
                    "История прежней адресной доставки и подтверждений получателей. "
                    "Текущая публикация в Kafka доступна через `/publication`."
                ),
            },
        ],
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    bearer = HTTPBearer(auto_error=False)

    def authorize(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> str:
        if credentials is None:
            raise HTTPException(
                401, "bearer token required", headers={"WWW-Authenticate": "Bearer"}
            )
        try:
            identity = authenticator.authenticate(credentials.credentials)
        except ValueError as error:
            raise HTTPException(401, "invalid bearer token") from error
        if "discovery.web.operator" not in identity.roles:
            raise HTTPException(403, "operator permission required")
        return identity.subject

    @api.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/readyz", include_in_schema=False)
    def ready() -> dict[str, str]:
        try:
            repository.verify_schema()
        except (SQLAlchemyError, RuntimeError):
            raise HTTPException(503, "owned storage is not ready") from None
        return {"status": "ready"}

    @api.get("/internal/modelz", include_in_schema=False)
    def model_component() -> dict[str, str]:
        """Expose no model identity, only the owner-local connector state."""
        model = compute_status(repository.engine)["model"]
        return {
            "owner": "advance-screening",
            "state": model_component_state(model),
        }

    @api.get("/overview", dependencies=[Depends(authorize)])
    def overview() -> dict[str, object]:
        return {
            "owner": repository.owner,
            "mode": repository.mode,
            **repository.processing(),
            "jobs": repository.jobs(limit=1),
            "processes": repository.processes.overview(),
        }

    @api.get("/jobs", dependencies=[Depends(authorize)], tags=["Задания"])
    def jobs(
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=100),
        active_only: bool = False,
        selection: str | None = None,
        observed_at: datetime | None = None,
        search: str = Query("", max_length=500),
    ) -> dict[str, object]:
        if observed_at is not None and observed_at.tzinfo is None:
            raise HTTPException(422, "observed_at requires a timezone")
        try:
            return repository.jobs(
                offset=offset,
                limit=limit,
                active_only=active_only,
                selection=selection,
                observed_at=observed_at,
                search=search,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @api.get("/model/status", dependencies=[Depends(authorize)], tags=["Модель"])
    def model_status() -> dict[str, Any]:
        return {"mode": repository.mode, **compute_status(repository.engine)}

    @api.get("/jobs/{job_id}", dependencies=[Depends(authorize)], tags=["Задания"])
    def details(job_id: str) -> dict[str, Any]:
        try:
            return repository.details(job_id)
        except KeyError as error:
            raise HTTPException(404, "unknown job") from error

    @api.get(
        "/compute-submissions",
        dependencies=[Depends(authorize)],
        tags=["Разбор запросов"],
        summary="Владельческий журнал вычислительных запросов",
    )
    def compute_queue(
        offset: int = Query(0, ge=0, le=1000000),
        limit: int = Query(25, ge=1, le=50),
        state: Literal["PENDING", "ALL"] = "PENDING",
    ) -> dict[str, Any]:
        result = Reconciliation(repository.engine).queue(
            offset=offset, limit=limit, state=state
        )
        if repository.mode != "SERVICE":
            for item in result["items"]:
                item.update(can_reconcile=False, can_retry=False)
        return result

    @api.get(
        "/jobs/{job_id}/compute-submissions",
        dependencies=[Depends(authorize)],
        tags=["Задания"],
        summary="История вычислительных запросов задания",
    )
    def compute_submissions(
        job_id: str, before_attempt: int | None = Query(None, ge=1)
    ) -> dict[str, Any]:
        try:
            result = Reconciliation(repository.engine).list(
                job_id, before_attempt=before_attempt
            )
            if repository.mode != "SERVICE":
                for item in result["items"]:
                    item.update(can_reconcile=False, can_retry=False)
            return result
        except KeyError as error:
            raise HTTPException(404, "unknown job") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @api.get(
        "/jobs/{job_id}/compute-submissions/{submission_id}",
        dependencies=[Depends(authorize)],
        tags=["Задания"],
        summary="Сохранённые данные вычислительного запроса",
    )
    def compute_submission(job_id: str, submission_id: str) -> dict[str, Any]:
        try:
            result = Reconciliation(repository.engine).details(job_id, submission_id)
            if repository.mode != "SERVICE":
                result.update(can_reconcile=False, can_retry=False)
            return result
        except KeyError as error:
            raise HTTPException(404, "unknown compute submission") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @api.post(
        "/jobs/{job_id}/compute-submissions/{submission_id}/reconciliation",
        tags=["Задания"],
        summary="Разобрать неопределённый результат запроса",
        description="RETRY разрешает новую попытку текущего задания; ABANDON завершает "
        "техническую работу без повтора и предметного решения. Обе команды сохраняют "
        "Process Control. Ключ выдаётся backend при чтении сохранённого запроса.",
        responses={
            409: {
                "description": "Снимок изменился, запрос ещё выполняется "
                "либо уже разобран"
            }
        },
    )
    def reconcile_compute(
        job_id: str,
        submission_id: str,
        body: ComputeReconciliationCommand,
        actor: Annotated[str, Depends(authorize)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, Any]:
        if repository.mode != "SERVICE":
            raise HTTPException(409, "ASC_PREVIEW_ACTIVATION_DISABLED")
        try:
            return Reconciliation(repository.engine).command(
                job_id,
                submission_id,
                body.model_dump(),
                actor=actor,
                command_id=idempotency_key,
            )
        except KeyError as error:
            raise HTTPException(404, "unknown compute submission") from error
        except ReconciliationConflict as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @api.get(
        "/jobs/{job_id}/evidence", dependencies=[Depends(authorize)], tags=["Задания"]
    )
    def evidence(job_id: str) -> dict[str, Any]:
        job = details(job_id)
        initial_request = None
        if repository.mode == "SERVICE":
            with repository.engine.connect() as connection:
                if OperatorReview.initial_review_allowed(connection, job):
                    with suppress(ValueError, KeyError, TypeError):
                        initial_request = model_request(job["context"])
        return {
            "owner": repository.owner,
            "job_id": job_id,
            "state": job["state"],
            "attempt": job["attempt"],
            "review_pending": job["review_pending"],
            "context": job["context"],
            "result": job["result"],
            "assessments": job["assessments"],
            "operator_decisions": job["operator_decisions"],
            "initial_review_request": initial_request,
        }

    @api.get(
        "/publication",
        dependencies=[Depends(authorize)],
        summary="Текущая публикация в Kafka",
    )
    def publication() -> dict[str, Any]:
        return publication_status(repository.engine)

    @api.get(
        "/delivery",
        dependencies=[Depends(authorize)],
        tags=["Архив"],
        summary="История прежней доставки",
        description=(
            "Последний полный снимок собственного журнала прежней адресной "
            "доставки и подтверждений получателей. Для текущих публикаций "
            "используйте `/publication`. Путь и формат ответа сохранены "
            "для совместимости; история не удаляется."
        ),
    )
    def delivery() -> dict[str, Any]:
        if snapshot is None:
            raise HTTPException(503, "receipt snapshot is not ready")
        try:
            return snapshot.get()
        except SnapshotUnavailable as error:
            raise HTTPException(
                503, str(error), headers={"Retry-After": str(error.retry_after)}
            ) from error

    @api.post("/jobs/{job_id}/decision", tags=["Задания"])
    def decide(
        job_id: str,
        body: OperatorDecision,
        actor: Annotated[str, Depends(authorize)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, Any]:
        if repository.mode != "SERVICE":
            raise HTTPException(409, "ASC_PREVIEW_ACTIVATION_DISABLED")
        try:
            return OperatorReview(repository.engine).decide(
                job_id,
                **body.model_dump(),
                actor=actor,
                idempotency_key=idempotency_key,
            )
        except KeyError as error:
            raise HTTPException(404, "unknown job") from error
        except ReviewConflict as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @api.get("/egress-access", dependencies=[Depends(authorize)])
    def egress_access() -> dict[str, Any]:
        return combined_status()

    @api.get(
        "/database-certificate", dependencies=[Depends(authorize)], tags=["Состояние"]
    )
    def database_certificate() -> dict[str, Any]:
        return sql_certificate_status()

    @api.get(
        "/telemetry-certificates", dependencies=[Depends(authorize)], tags=["Состояние"]
    )
    def telemetry_certificates() -> dict[str, Any]:
        return telemetry_certificate_status()

    @api.get("/metrics", include_in_schema=False, response_class=PlainTextResponse)
    def metrics() -> str:
        # This endpoint is confined to the owner-local operator/telemetry networks.
        if metrics_snapshot is None:
            raise HTTPException(503, "ASC_METRICS_WARMING")
        try:
            result = render(metrics_snapshot.get())
        except SnapshotUnavailable:
            raise HTTPException(503, "ASC_METRICS_WARMING") from None
        return (
            result
            + access_metrics()
            + sql_certificate_metrics()
            + telemetry_certificate_metrics()
        )

    register_process_routes(
        api,
        repository.processes,
        authorize,
        tag="Процессы",
        idempotency_key_dependency=process_command_id,
    )
    _describe_process_command(api)
    install_documentation(api, issuer=issuer, client_id=client_id)
    return api
