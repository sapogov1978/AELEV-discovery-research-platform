"""HTTP compatibility and bounded dispatch; repository/auth here are unit fixtures."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import Message

import discovery_scope.api as api
from discovery_scope.auth import OperatorIdentity
from discovery_scope.storage import Repository


class FixtureRepository:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.calls: list[tuple[object, str, str]] = []

    def verify_schema(self) -> None:
        if not self.healthy:
            raise SQLAlchemyError("private fixture SQL diagnostic")

    def snapshot(self) -> dict[str, int]:
        return {"entry_count": 2, "delivered_entries": 1, "unpublished_events": 3}

    def process_state(self) -> dict[str, str]:
        return {"owner": "discovery-scope", "state": "ONLINE"}

    def replace(
        self, value: object, *, actor_id: str, idempotency_key: str
    ) -> dict[str, object]:
        self.calls.append((value, actor_id, idempotency_key))
        if isinstance(value, dict) and "raise" in value:
            raise ValueError(str(cast(dict[str, object], value)["raise"]))
        return {"actor": actor_id, "command_id": idempotency_key, "request": value}


class FixtureAuthenticator:
    def authenticate(self, token: str) -> OperatorIdentity:
        if token not in {"valid", "no-role"}:
            raise ValueError("invalid test token")
        return OperatorIdentity(
            "signed-actor",
            (
                frozenset({"discovery.scope.operator"})
                if token == "valid"
                else frozenset()
            ),
        )


GOLDEN = cast(
    list[dict[str, Any]],
    json.loads(
        (Path(__file__).parent / "fixtures/legacy-http-golden.json").read_text()
    )["cases"],
)


@pytest.mark.parametrize("case", GOLDEN, ids=[case["name"] for case in GOLDEN])
def test_supported_wire_contract_matches_pre_asgi_capture(case: dict[str, Any]) -> None:
    repository = FixtureRepository(healthy=case["name"] != "not-ready")
    app = api.create_app(cast(Repository, repository), FixtureAuthenticator())
    with TestClient(app) as client:
        result = client.request(
            case["method"],
            case["path"],
            content=(
                base64.b64decode(case["body"]) if case["body"] is not None else None
            ),
            headers=case["headers"],
            follow_redirects=False,
        )
    expected = case["expected"]
    assert result.status_code == expected["status"]
    assert result.content == base64.b64decode(expected["body"])
    assert {
        key: value
        for key, value in result.headers.items()
        if key
        in {
            "content-type",
            "cache-control",
            "x-content-type-options",
            "www-authenticate",
        }
    } == expected["headers"]
    if case["name"] == "put-valid":
        assert repository.calls[0][1:] == ("signed-actor", "stable-command")


@pytest.mark.parametrize(
    "headers,content",
    [
        ({"Content-Length": "1"}, b"{}"),
        ({"Content-Length": "3"}, b"{}"),
        ({"Content-Length": "-1"}, b"{}"),
        ({"Content-Length": "+2"}, b"{}"),
        ({"Content-Length": "9" * 5000}, b"{}"),
        ({"Content-Length": "2", "Transfer-Encoding": "chunked"}, b"{}"),
    ],
)
def test_bad_framing_cannot_reach_command(
    headers: dict[str, str], content: bytes
) -> None:
    repository = FixtureRepository()
    app = api.create_app(cast(Repository, repository), FixtureAuthenticator())
    with TestClient(app) as client:
        result = client.put(
            "/scope",
            content=content,
            headers={"Authorization": "Bearer valid", **headers},
        )
    assert result.status_code == 413
    assert result.json() == {"error": "DSC_COMMAND_SIZE_INVALID"}
    assert repository.calls == []


def test_timeout_before_body_does_not_mutate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FixtureRepository()
    app = api.create_app(cast(Repository, repository), FixtureAuthenticator())
    monkeypatch.setattr(api, "BODY_TIMEOUT_SECONDS", 0.01)
    messages: list[Message] = []

    async def exercise() -> None:
        async def receive() -> Message:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        async def send(message: Message) -> None:
            messages.append(message)

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "scheme": "http",
                "method": "PUT",
                "path": "/scope",
                "raw_path": b"/scope",
                "query_string": b"",
                "headers": [
                    (b"authorization", b"Bearer valid"),
                    (b"content-length", b"2"),
                ],
                "server": ("unit.invalid", 80),
                "client": ("127.0.0.1", 1),
            },
            receive,
            send,
        )

    asyncio.run(exercise())
    assert messages[0]["status"] == 408
    assert json.loads(messages[1]["body"]) == {"error": "DSC_COMMAND_TIMEOUT"}
    assert repository.calls == []


def test_liveness_avoids_storage_auth_and_blocked_thread_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def blocked(*args: object, **kwargs: object) -> object:
        raise AssertionError("liveness must not enter dependency thread pool")

    monkeypatch.setattr(api, "run_in_threadpool", blocked)
    with TestClient(
        api.create_app(cast(Repository, FixtureRepository(False)))
    ) as client:
        result = client.get("/healthz")
    assert result.status_code == 200 and result.content == b'{"status":"ok"}'


def test_unavailable_authenticator_preserves_error_envelope() -> None:
    with TestClient(api.create_app(cast(Repository, FixtureRepository()))) as client:
        result = client.get("/scope", headers={"Authorization": "Bearer valid"})
    assert result.status_code == 503
    assert result.json() == {"error": "DSC_OIDC_UNAVAILABLE"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/scope/"])
def test_framework_does_not_add_contract_routes_or_redirect(path: str) -> None:
    with TestClient(api.create_app(cast(Repository, FixtureRepository()))) as client:
        result = client.get(path, follow_redirects=False)
    assert result.status_code == 404
    assert result.json() == {"error": "DSC_ROUTE_NOT_FOUND"}
