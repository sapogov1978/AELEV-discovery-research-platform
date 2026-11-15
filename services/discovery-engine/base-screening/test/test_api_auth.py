from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, cast
from unittest.mock import Mock

from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import StreamingResponse

from base_screening.api import (
    FrontierOperatorDecisionRequest,
    create_api,
    operator_command_id,
)
from base_screening.repository import Repository


class RepositoryStub:
    _engine = Mock()
    processes = Mock()

    def overview(self) -> dict[str, object]:
        return {}


def test_operator_token_is_an_oauth2_dependency_not_a_query_parameter() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    operation = api.openapi()["paths"]["/overview"]["get"]

    assert operation["security"] == [{"OAuth2AuthorizationCodeBearer": []}]
    assert all(
        parameter["name"] != "token" for parameter in operation.get("parameters", [])
    )


def test_frontier_search_is_an_optional_bounded_query_parameter() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    parameters = api.openapi()["paths"]["/frontier/items"]["get"]["parameters"]
    search = next(item for item in parameters if item["name"] == "search")
    scope = next(item for item in parameters if item["name"] == "scope")

    assert search["required"] is False
    assert {item.get("maxLength") for item in search["schema"]["anyOf"]} == {
        500,
        None,
    }
    assert scope["schema"]["enum"] == ["all", "forwarded", "rejected", "incoming"]


def test_frontier_openapi_connects_list_identity_to_current_state() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    schema = api.openapi()
    list_operation = schema["paths"]["/frontier/items"]["get"]
    detail_operation = schema["paths"]["/frontier/items/{frontier_id}"]["get"]
    identifier = next(
        item for item in detail_operation["parameters"] if item["name"] == "frontier_id"
    )
    list_schema_name = list_operation["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].rsplit("/", 1)[-1]
    list_schema = schema["components"]["schemas"][list_schema_name]
    item_schema_name = list_schema["properties"]["items"]["items"]["$ref"].rsplit(
        "/", 1
    )[-1]
    item_schema = schema["components"]["schemas"][item_schema_name]

    assert list_operation["summary"] == "Список текущих записей frontier"
    assert "items[].frontier_id" in list_operation["description"]
    assert "GET /frontier/items" in identifier["description"]
    assert "вручную вычислять его не нужно" in identifier["description"]
    assert detail_operation["summary"] == (
        "Текущее состояние и история записи frontier"
    )
    assert "техническое состояние state" in detail_operation["description"]
    assert item_schema["properties"]["state"]["description"] == (
        "Текущее техническое состояние записи frontier."
    )
    assert item_schema["properties"]["route"]["description"] == (
        "Текущий результат маршрутизации страницы."
    )


def test_swagger_groups_routes_by_operator_area() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    schema = api.openapi()
    assert [tag["name"] for tag in schema["tags"]] == [
        "default",
        "processes",
        "frontier",
        "workers",
        "metrics",
        "delivery",
    ]
    assert schema["paths"]["/healthz"]["get"]["tags"] == ["default"]
    assert schema["paths"]["/readyz"]["get"]["tags"] == ["default"]
    assert schema["paths"]["/overview"]["get"]["tags"] == ["default"]
    assert "/frontier/summary" not in schema["paths"]
    assert schema["paths"]["/delivery"]["get"]["tags"] == ["default"]
    assert schema["paths"]["/metrics"]["get"]["tags"] == ["metrics"]
    assert "/events" not in schema["paths"]
    for path, methods in schema["paths"].items():
        if path == "/metrics":
            continue
        for operation in methods.values():
            if path in {"/healthz", "/readyz", "/overview", "/delivery"}:
                expected_tag = "default"
            elif path.startswith("/frontier"):
                expected_tag = "frontier"
            elif path.startswith("/processes"):
                expected_tag = "processes"
            elif path.startswith("/workers"):
                expected_tag = "workers"
            elif path.startswith("/deliveries/"):
                expected_tag = "delivery"
            else:
                raise AssertionError(f"route has no operator area: {path}")
            assert operation["tags"] == [expected_tag]


def test_events_stream_starts_immediately_and_disables_buffering() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )
    route = cast(
        APIRoute,
        next(
            route for route in api.routes if getattr(route, "path", None) == "/events"
        ),
    )

    class ConnectedRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def first_frame() -> tuple[StreamingResponse, str]:
        endpoint = cast(
            Callable[[ConnectedRequest], Awaitable[StreamingResponse]], route.endpoint
        )
        response = await endpoint(ConnectedRequest())
        body = cast(AsyncGenerator[str], response.body_iterator)
        frame = await anext(body)
        await body.aclose()
        return response, frame

    response, frame = asyncio.run(first_frame())

    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert frame == ": connected\n\n"


def test_workers_document_only_current_triage_executors() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    schema = api.openapi()
    operation = schema["paths"]["/workers"]["get"]
    assert operation["summary"] == "Текущие исполнители базового отсева"
    assert "не история контейнеров" in operation["description"]
    assert "не старше одной минуты" in operation["description"]
    drain = schema["paths"]["/workers/{worker_id}/drain"]["post"]
    assert "из текущего ответа GET /workers" in drain["description"]


def test_frontier_commands_are_authenticated_and_server_identified() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    schema = api.openapi()
    for suffix in ("decision", "reschedule"):
        operation = schema["paths"][f"/frontier/items/{{frontier_id}}/{suffix}"]["post"]
        assert operation["security"] == [{"OAuth2AuthorizationCodeBearer": []}]
        assert not any(
            item["name"] == "Idempotency-Key"
            for item in operation.get("parameters", [])
        )
        assert "идентификатор команды создаёт backend" in operation["description"]

    decision_operation = schema["paths"]["/frontier/items/{frontier_id}/decision"][
        "post"
    ]
    request_ref = decision_operation["requestBody"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    request_schema = schema["components"]["schemas"][request_ref.rsplit("/", 1)[-1]]
    assert "comment" in request_schema["properties"]
    assert "rationale" not in request_schema["properties"]
    assert "почему страницу" in request_schema["properties"]["comment"]["description"]
    assert "поле comment" in decision_operation["description"]

    legacy_request = FrontierOperatorDecisionRequest.model_validate(
        {"action": "REJECT", "rationale": "legacy client"}
    )
    assert legacy_request.comment == "legacy client"


def test_process_command_is_authenticated_revisioned_and_server_identified() -> None:
    api = create_api(
        cast(Repository, cast(Any, RepositoryStub())),
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="base-screening-swagger",
    )

    paths = api.openapi()["paths"]
    assert "/processes/{role}/commands" not in paths
    operation = paths["/processes/{process_name}/commands"]["post"]
    parameters = operation["parameters"]
    schema_ref = operation["requestBody"]["content"]["application/json"]["schema"]
    schema_name = schema_ref["$ref"].rsplit("/", 1)[-1]
    command_schema = api.openapi()["components"]["schemas"][schema_name]

    assert operation["security"] == [{"OAuth2AuthorizationCodeBearer": []}]
    assert not any(item["name"] == "Idempotency-Key" for item in parameters)
    process_name = next(item for item in parameters if item["name"] == "process_name")
    assert (
        "Имя управляемого фонового процесса Base Screening"
        in process_name["description"]
    )
    assert "не действие команды" in operation["description"]
    assert "поле `action`" in operation["description"]
    assert operation["summary"] == "Управлять видом работы Base Screening"
    assert {"action", "expected_revision", "rationale"} <= set(
        command_schema["required"]
    )


def test_process_command_id_is_generated_but_accepts_a_retry_key() -> None:
    generated = operator_command_id(Request({"type": "http", "headers": []}))
    assert str(uuid.UUID(generated)) == generated

    supplied = operator_command_id(
        Request(
            {
                "type": "http",
                "headers": [(b"idempotency-key", b"stable-retry-key")],
            }
        )
    )
    assert supplied == "stable-retry-key"
