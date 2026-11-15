"""Authenticated operator API for the base-screening owner surface."""

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal, cast

from aelev_delivery.read_projection import PostgresSnapshotStore
from aelev_delivery.snapshot import DeliverySnapshot, SnapshotUnavailable
from aelev_runtime.process_api import register_process_routes
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.security import OAuth2AuthorizationCodeBearer
from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field

from base_screening import health_heartbeat
from base_screening.auth import OidcAuthenticator
from base_screening.delivery_routes import create_journal
from base_screening.documentation import install_documentation
from base_screening.overview_cache import OverviewCache, OverviewUnavailable
from base_screening.repository import InputConflictError, Repository


class FrontierRescheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    next_attempt_at: AwareDatetime | None = None
    reason_code: Literal[
        "OPERATOR_RECHECK",
        "POLICY_CHANGED",
        "INCIDENT_RECOVERY",
        "TECHNICAL_RECOVERY",
    ]
    rationale: str = Field(default="", max_length=2000)


class FrontierOperatorDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["ACCEPT", "REJECT"]
    comment: str = Field(
        default="",
        max_length=2000,
        validation_alias=AliasChoices("comment", "rationale"),
        description=(
            "Необязательный комментарий оператора, объясняющий, почему страницу "
            "нужно передать дальше или отсеять."
        ),
    )


class DeliveryCancellationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_generation: int = Field(ge=1, strict=True)
    expected_payload_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    rationale: str = Field(min_length=1, max_length=2000)


class FrontierItemResponse(BaseModel):
    """Current operator-facing state of one durable frontier item."""

    model_config = ConfigDict(extra="allow")

    frontier_id: str = Field(
        min_length=1,
        max_length=160,
        description=(
            "Устойчивый идентификатор записи. Его нужно скопировать из "
            "items[].frontier_id ответа GET /frontier/items."
        ),
    )
    url: str = Field(description="Канонический URL страницы этой записи frontier.")
    domain_name: str = Field(description="Домен, полученный через Zone Ingestion.")
    state: str = Field(description="Текущее техническое состояние записи frontier.")
    state_explanation: str = Field(
        description="Пояснение текущего технического состояния для оператора."
    )
    route: Literal["INCOMING", "FORWARDED", "REJECTED"] = Field(
        description="Текущий результат маршрутизации страницы."
    )
    route_explanation: str = Field(
        description="Пояснение текущего результата маршрутизации."
    )
    last_reason_code: str | None = Field(
        default=None,
        description="Последняя сохранённая техническая или предметная причина.",
    )
    last_reason_explanation: str | None = Field(
        default=None,
        description="Пояснение последней причины для оператора.",
    )


class FrontierPageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    items: list[FrontierItemResponse] = Field(
        description=(
            "Текущие записи страницы выдачи; frontier_id каждой записи можно "
            "передать в GET /frontier/items/{frontier_id}."
        )
    )
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=500)
    offset: int = Field(ge=0)
    previous_offset: int | None = Field(default=None, ge=0)
    next_offset: int | None = Field(default=None, ge=0)


class FrontierWorkerResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_id: str = Field(description="Идентификатор текущего исполнителя triage.")
    heartbeat_at: AwareDatetime = Field(
        description="Время последнего сигнала исполнителя, не старше одной минуты."
    )
    current_frontier_id: str | None = Field(
        description=(
            "Текущая карточка только при действующей аренде этого исполнителя; "
            "для свободного исполнителя значение отсутствует."
        )
    )
    draining: bool = Field(
        description="Исполнитель прекращает получать новые карточки."
    )
    state: Literal["IDLE", "BUSY", "DRAINING"] = Field(
        description="Текущее состояние живого исполнителя."
    )


class FrontierWorkersResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[FrontierWorkerResponse]
    total: int = Field(ge=0)
    summary: str


class FrontierDetailResponse(FrontierItemResponse):
    """Current state and retained history of one durable frontier item."""

    provenance: list[dict[str, Any]] = Field(
        description="История происхождения записи из Zone Ingestion."
    )
    triage_history: list[dict[str, Any]] = Field(
        description="История результатов базового отсева."
    )
    redirect_history: list[dict[str, Any]] = Field(
        description="Сохранённая цепочка наблюдавшихся перенаправлений."
    )
    operator_commands: list[dict[str, Any]] = Field(
        description="Аудит команд оператора для этой записи."
    )
    snapshots: list[dict[str, Any]] = Field(
        description="Сохранённые неизменяемые снимки страницы."
    )
    feature_sets: list[dict[str, Any]] = Field(
        description="Сохранённые буквальные признаки страницы."
    )
    sections: list[dict[str, Any]] = Field(
        description="Сохранённые разделы страницы и история их проверок."
    )
    policy_decisions: list[dict[str, Any]] = Field(
        description="История буквальных решений по политике."
    )


FrontierId = Annotated[
    str,
    Path(
        min_length=1,
        max_length=160,
        description=(
            "Устойчивый frontier_id из items[].frontier_id ответа "
            "GET /frontier/items; вручную вычислять его не нужно."
        ),
    ),
]


def operator_command_id(request: Request) -> str:
    supplied = request.headers.get("Idempotency-Key")
    if supplied is None:
        return str(uuid.uuid4())
    if not supplied or len(supplied) > 200:
        raise HTTPException(
            422,
            "Idempotency-Key must contain between 1 and 200 characters",
        )
    return supplied


def _describe_process_command(api: FastAPI) -> None:
    route = next(
        route
        for route in api.routes
        if isinstance(route, APIRoute)
        and route.path == "/processes/{process_name}/commands"
        and route.methods is not None
        and "POST" in route.methods
    )
    route.summary = "Управлять видом работы Base Screening"
    route.description = (
        "`process_name` — имя управляемого фонового процесса Base Screening, а не "
        "действие команды и не роль пользователя. Действие `PAUSE`, `RESUME` "
        "или `RESET` передаётся в поле `action` тела запроса."
    )
    process_name_parameter = next(
        parameter
        for parameter in route.dependant.path_params
        if parameter.name == "process_name"
    )
    process_name_parameter.field_info.description = (
        "Имя управляемого фонового процесса Base Screening: durable-delivery, "
        "snapshot-recovery, triage, outbox или delta-consumer."
    )


def create_api(
    repository: Repository,
    *,
    authenticator: OidcAuthenticator | None,
    oidc_issuer: str,
    oidc_client_id: str,
    allowed_origins: tuple[str, ...] = (),
) -> FastAPI:
    delivery_snapshot = DeliverySnapshot(
        create_journal(
            repository._engine,  # pyright: ignore[reportPrivateUsage]
        ).statistics,
        store=PostgresSnapshotStore(repository._engine, "base-screening:delivery:v1"),  # pyright: ignore[reportPrivateUsage]
    )

    @asynccontextmanager
    async def lifespan(_api: FastAPI) -> AsyncGenerator[None]:
        delivery_snapshot.warm()
        heartbeat = asyncio.create_task(health_heartbeat.api_loop())
        try:
            yield
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            delivery_snapshot.close()

    api = FastAPI(
        title="DRP Base Screening",
        version="0.2.0",
        description=(
            "Ограниченное чтение публичной страницы, буквальное сравнение с "
            "локализованной политикой и передача неотклонённых страниц дальше."
        ),
        openapi_tags=[
            {
                "name": "default",
                "description": (
                    "Обзорное состояние сервиса, живость, готовность и доставка."
                ),
            },
            {
                "name": "processes",
                "description": "Состояние и управление процессами Base Screening.",
            },
            {
                "name": "frontier",
                "description": "Просмотр и управление frontier Base Screening.",
            },
            {
                "name": "workers",
                "description": "Состояние и управление рабочими процессами.",
            },
            {
                "name": "metrics",
                "description": "Метрики Prometheus.",
            },
            {
                "name": "delivery",
                "description": "Аудируемое восстановление доставки отмен.",
            },
        ],
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    install_documentation(api, issuer=oidc_issuer, client_id=oidc_client_id)
    if allowed_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        )
    oauth2 = OAuth2AuthorizationCodeBearer(
        authorizationUrl=f"{oidc_issuer}/protocol/openid-connect/auth",
        tokenUrl=f"{oidc_issuer}/protocol/openid-connect/token",
        auto_error=False,
    )

    def operator(token: str | None = Depends(oauth2)) -> str:
        if authenticator is None:
            raise HTTPException(503, "OIDC authentication is not configured")
        if token is None:
            raise HTTPException(401, "bearer token required")
        try:
            identity = authenticator.authenticate(token)
        except ValueError as error:
            raise HTTPException(401, str(error)) from error
        if "discovery.web.operator" not in identity.roles:
            raise HTTPException(403, "operator lacks discovery.web.operator role")
        return identity.subject

    register_process_routes(
        api,
        repository.processes,
        operator,
        tag="processes",
        idempotency_key_dependency=operator_command_id,
        path_parameter_name="process_name",
    )
    _describe_process_command(api)

    @api.get("/healthz", tags=["default"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/readyz", tags=["default"])
    def ready() -> dict[str, str]:
        try:
            repository.verify_schema()
        except Exception as error:
            raise HTTPException(503, "database or schema is unavailable") from error
        return {"status": "ready"}

    overview_cache = OverviewCache(repository.overview, ttl_seconds=30)

    def overview_values() -> dict[str, Any]:
        try:
            return cast(dict[str, Any], json.loads(overview_cache.get()))
        except OverviewUnavailable as error:
            raise HTTPException(
                503, str(error), headers={"Retry-After": str(error.retry_after)}
            ) from error

    @api.get(
        "/overview",
        dependencies=[Depends(operator)],
        tags=["default"],
        responses={503: {"description": "Обзор временно недоступен"}},
    )
    def overview() -> dict[str, object]:
        values = overview_values()
        return {
            "summary": (
                f"Принято пакетов: {values['accepted_events']}; "
                f"активных записей зон: {values['active_delegations']}; "
                f"заданий в очереди: {values['queue']['depth']}"
            ),
            **values,
        }

    @api.get("/delivery", dependencies=[Depends(operator)], tags=["default"])
    def delivery() -> dict[str, object]:
        try:
            return delivery_snapshot.get()
        except SnapshotUnavailable as error:
            raise HTTPException(
                503, str(error), headers={"Retry-After": str(error.retry_after)}
            ) from error

    @api.get(
        "/events",
        dependencies=[Depends(operator)],
        include_in_schema=False,
    )
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            yield ": connected\n\n"
            previous = ""
            while not await request.is_disconnected():
                try:
                    payload = await asyncio.to_thread(overview_cache.get)
                except OverviewUnavailable:
                    previous = ""
                    yield (
                        'event: error\ndata: {"code":"OVERVIEW_UNAVAILABLE",'
                        '"retry_after":2}\n\n'
                    )
                    await asyncio.sleep(OverviewUnavailable.retry_after)
                    continue
                if payload != previous:
                    yield f"event: overview\ndata: {payload}\n\n"
                    previous = payload
                else:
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

    @api.get("/metrics", tags=["metrics"])
    def metrics() -> PlainTextResponse:
        values = overview_values()
        lines = [
            "# TYPE aelev_base_screening_frontier gauge",
            *(
                f'aelev_base_screening_frontier{{state="{state}"}} {count}'
                for state, count in sorted(values["frontier_by_state"].items())
            ),
            "# TYPE aelev_base_screening_frontier_route gauge",
            *(
                f'aelev_base_screening_frontier_route{{route="{route}"}} {count}'
                for route, count in sorted(values["frontier_by_route"].items())
            ),
            "# TYPE aelev_base_screening_localizations gauge",
            *(
                f'aelev_base_screening_localizations{{state="{state}"}} {count}'
                for state, count in sorted(values["localizations_by_state"].items())
            ),
            (
                "aelev_base_screening_localization_oldest_open_seconds "
                f"{values['localization_oldest_open_seconds']}"
            ),
            f"aelev_base_screening_accepted_events {values['accepted_events']}",
            f"aelev_base_screening_quarantined_events {values['quarantined_events']}",
            f"aelev_base_screening_pending_outbox {values['pending_outbox']}",
            "# TYPE aelev_base_screening_pending_transfers gauge",
            f"aelev_base_screening_pending_transfers {values['pending_transfers']}",
            "# TYPE aelev_base_screening_published_transfers gauge",
            f"aelev_base_screening_published_transfers {values['published_transfers']}",
            "# TYPE aelev_base_screening_queue_depth gauge",
            f"aelev_base_screening_queue_depth {values['queue']['depth']}",
            "# TYPE aelev_base_screening_processing_active gauge",
            "aelev_base_screening_processing_active "
            f"{1 if values['queue']['processing_active'] else 0}",
            "# TYPE aelev_base_screening_completed_last_hour gauge",
            "aelev_base_screening_completed_last_hour "
            f"{values['triage_progress']['completed_last_hour']}",
            "# TYPE aelev_base_screening_completed_last_24_hours gauge",
            "aelev_base_screening_completed_last_24_hours "
            f"{values['triage_progress']['completed_last_24_hours']}",
            "# TYPE aelev_base_screening_processed_last_hour gauge",
            "aelev_base_screening_processed_last_hour "
            f"{values['processing_progress']['completed_last_hour']}",
            "# TYPE aelev_base_screening_processed_last_24_hours gauge",
            "aelev_base_screening_processed_last_24_hours "
            f"{values['processing_progress']['completed_last_24_hours']}",
        ]
        return PlainTextResponse("\n".join(lines) + "\n")

    @api.get(
        "/workers",
        dependencies=[Depends(operator)],
        tags=["workers"],
        response_model=FrontierWorkersResponse,
        summary="Текущие исполнители базового отсева",
        description=(
            "Показывает только исполнителей triage с heartbeat не старше одной "
            "минуты. Это не история контейнеров и не перечень логических процессов. "
            "current_frontier_id присутствует только при действующей аренде карточки."
        ),
    )
    def workers() -> dict[str, object]:
        items = repository.workers()
        return {
            "items": items,
            "total": len(items),
            "summary": f"Активных исполнителей: {len(items)}",
        }

    @api.post(
        "/workers/{worker_id}/drain",
        tags=["workers"],
        summary="Прекратить выдачу новых карточек исполнителю",
        description=(
            "Принимает worker_id из текущего ответа GET /workers. Устаревший или "
            "неизвестный идентификатор возвращает 404."
        ),
    )
    def drain_worker(
        worker_id: str,
        actor: Annotated[str, Depends(operator)],
    ) -> dict[str, object]:
        del actor
        try:
            return repository.set_worker_draining(worker_id, draining=True)
        except KeyError as error:
            raise HTTPException(404, "worker not found") from error

    @api.get(
        "/frontier/items",
        dependencies=[Depends(operator)],
        tags=["frontier"],
        response_model=FrontierPageResponse,
        summary="Список текущих записей frontier",
        description=(
            "Возвращает текущие записи frontier после фильтрации и пагинации. "
            "Поле items[].frontier_id является входом для детального маршрута "
            "GET /frontier/items/{frontier_id}."
        ),
    )
    def frontier_items(
        state: str | None = Query(default=None, max_length=32),
        zone: str | None = Query(default=None, max_length=253),
        domain_prefix: str | None = Query(default=None, max_length=253),
        search: str | None = Query(default=None, max_length=500),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        scope: Literal["all", "forwarded", "rejected", "incoming"] = "all",
    ) -> dict[str, object]:
        normalized_state = state.upper() if state else None
        normalized_zone = zone.lower().rstrip(".") if zone else None
        normalized_domain_prefix = (
            domain_prefix.lower().rstrip(".") if domain_prefix else None
        )
        normalized_search = (
            search.strip().lower() if search and search.strip() else None
        )
        items, total = repository.frontier_page(
            state=normalized_state,
            zone_name=normalized_zone,
            domain_prefix=normalized_domain_prefix,
            search=normalized_search,
            limit=limit,
            offset=offset,
            scope=scope,
        )
        page_end = offset + len(items)
        return {
            "summary": f"Показано страниц: {len(items)} из {total}",
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "previous_offset": max(0, offset - limit) if offset > 0 else None,
            "next_offset": page_end if page_end < total else None,
        }

    @api.get(
        "/frontier/items/{frontier_id}",
        dependencies=[Depends(operator)],
        tags=["frontier"],
        response_model=FrontierDetailResponse,
        summary="Текущее состояние и история записи frontier",
        description=(
            "Показывает текущее техническое состояние state, операторское "
            "пояснение, результат маршрутизации route и сохранённую историю "
            "одной записи. frontier_id берётся из items[].frontier_id ответа "
            "GET /frontier/items."
        ),
    )
    def frontier_details(frontier_id: FrontierId) -> dict[str, object]:
        try:
            return repository.frontier_details(frontier_id)
        except KeyError as error:
            raise HTTPException(404, "frontier item not found") from error

    @api.post(
        "/frontier/items/{frontier_id}/reschedule",
        tags=["frontier"],
        summary="Назначить повторную проверку записи frontier",
        description=(
            "Назначает повторную проверку точной записи. Технический "
            "идентификатор команды создаёт backend; оператор его не передаёт."
        ),
    )
    def reschedule_frontier(
        frontier_id: FrontierId,
        request: FrontierRescheduleRequest,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        try:
            return repository.reschedule_frontier(
                frontier_id,
                actor_id=actor,
                idempotency_key=idempotency_key,
                next_attempt_at=request.next_attempt_at,
                reason_code=request.reason_code,
                rationale=request.rationale,
            )
        except KeyError as error:
            raise HTTPException(404, "frontier item not found") from error
        except InputConflictError as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @api.post(
        "/frontier/items/{frontier_id}/decision",
        tags=["frontier"],
        summary="Изменить маршрут записи frontier",
        description=(
            "Сохраняет ручное решение ACCEPT или REJECT для точной записи. "
            "Необязательное поле comment содержит понятное человеку объяснение "
            "решения. "
            "Технический идентификатор команды создаёт backend; оператор и UI "
            "его не передают."
        ),
    )
    def decide_frontier(
        frontier_id: FrontierId,
        request: FrontierOperatorDecisionRequest,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        try:
            return repository.record_operator_decision(
                frontier_id,
                actor_id=actor,
                idempotency_key=idempotency_key,
                action=request.action,
                rationale=request.comment,
            )
        except KeyError as error:
            raise HTTPException(404, "frontier item not found") from error
        except InputConflictError as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @api.post(
        "/deliveries/{delivery_id}/cancellation",
        status_code=202,
        tags=["delivery"],
        summary="Доставить ранее сохранённую отмену",
        description=(
            "Для точного архивного REQUEST уже отменённого задания сохраняет "
            "CANCEL и аудит в одной транзакции. Проверяет digest и поколение; "
            "сохраняет исходный архив и решения, не включает обработку очередей. "
            "Квитанция подтверждает локальную запись, приём проверяется отдельно."
        ),
    )
    def cancel_retained_delivery(
        delivery_id: Annotated[
            str,
            Path(
                min_length=1,
                max_length=160,
                description="Идентификатор точной архивной передачи.",
            ),
        ],
        request: DeliveryCancellationRequest,
        actor: Annotated[str, Depends(operator)],
        idempotency_key: Annotated[str, Depends(operator_command_id)],
    ) -> dict[str, object]:
        try:
            return repository.reconcile_cancelled_delivery(
                delivery_id,
                actor_id=actor,
                idempotency_key=idempotency_key,
                expected_generation=request.expected_generation,
                expected_payload_digest=request.expected_payload_digest,
                rationale=request.rationale,
            )
        except KeyError as error:
            raise HTTPException(404, "archived delivery not found") from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    return api
