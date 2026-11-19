"""Legacy wire parity and bounded requests; all fixtures here are HTTP-only."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from http_contract_fixture import (
    FixtureAuthenticator,
    FixtureReconciliation,
    FixtureRepository,
)
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import Message

import deep_screening.api as api
from deep_screening.storage import Repository

GOLDEN = cast(
    list[dict[str, Any]],
    json.loads(
        (Path(__file__).parent / "fixtures/legacy-http-golden.json").read_text()
    )["cases"],
)


@pytest.mark.parametrize("case", GOLDEN, ids=[case["name"] for case in GOLDEN])
def test_wire_contract_matches_legacy_capture(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = FixtureRepository()
    monkeypatch.setattr(api, "Reconciliation", FixtureReconciliation)
    monkeypatch.setattr(api, "_now", lambda: "2026-11-19T00:00:00Z")
    app = api.create_app(
        cast(Repository, fixture) if case["admitted"] else None, FixtureAuthenticator()
    )
    with TestClient(app) as client:
        result = client.request(
            case["method"],
            case["path"],
            content=None if case["body"] is None else base64.b64decode(case["body"]),
            headers=case["headers"],
            follow_redirects=False,
        )
    expected = case["expected"]
    assert result.status_code == expected["status"]
    assert result.content == base64.b64decode(expected["body"])
    assert {
        k: v
        for k, v in result.headers.items()
        if k
        in {
            "content-type",
            "cache-control",
            "x-content-type-options",
            "www-authenticate",
        }
    } == expected["headers"]
    if case["name"] == "worker-pause":
        assert fixture.calls[0]["args"] == (
            "worker",
            "PAUSE",
            2,
            "signed-actor",
            "Операторская команда",
        )
    if case["name"] == "decision":
        assert fixture.calls[0]["job_id"] == "a%3Ab"


@pytest.mark.parametrize(
    "headers,body",
    [
        ({"Content-Length": "1"}, b"{}"),
        ({"Content-Length": "3"}, b"{}"),
        ({"Content-Length": "-1"}, b"{}"),
        ({"Content-Length": "+2"}, b"{}"),
        ({"Content-Length": "9" * 5000}, b"{}"),
        ({"Content-Length": "1048577"}, b"{}"),
        ({"Content-Length": "2", "Transfer-Encoding": "chunked"}, b"{}"),
    ],
)
def test_framing_refusal_never_mutates(headers: dict[str, str], body: bytes) -> None:
    fixture = FixtureRepository()
    with TestClient(
        api.create_app(cast(Repository, fixture), FixtureAuthenticator())
    ) as client:
        result = client.post(
            "/processes/worker/commands",
            content=body,
            headers={"Authorization": "Bearer valid", **headers},
        )
    assert result.status_code == 400 and result.json() == {
        "detail": "DSS_COMMAND_SIZE_INVALID"
    }
    assert fixture.calls == []


@pytest.mark.parametrize("healthy,configured", [(False, True), (True, False)])
def test_readiness_requires_own_sql_but_liveness_does_not(
    healthy: bool, configured: bool
) -> None:
    fixture = FixtureRepository()
    fixture.healthy = healthy
    with TestClient(
        api.create_app(cast(Repository, fixture) if configured else None)
    ) as client:
        assert client.get("/healthz").content == b'{"status":"ok"}'
        result = client.get("/readyz")
    assert result.status_code == 503 and result.content == b'{"status":"not-ready"}'


def test_liveness_bypasses_dependency_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    async def blocked(*args: object, **kwargs: object) -> object:
        raise AssertionError("liveness entered dependency pool")

    monkeypatch.setattr(api, "run_in_threadpool", blocked)
    with TestClient(api.create_app()) as client:
        assert client.get("/healthz").content == b'{"status":"ok"}'


def test_sql_failure_returns_safe_503(monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = FixtureRepository()

    def fail() -> dict[str, Any]:
        raise SQLAlchemyError("private SQL credentials")

    monkeypatch.setattr(fixture, "snapshot", fail)
    with TestClient(
        api.create_app(cast(Repository, fixture), FixtureAuthenticator())
    ) as client:
        result = client.get("/overview", headers={"Authorization": "Bearer valid"})
    assert result.status_code == 503
    assert result.json() == {"detail": "DSS_REPOSITORY_UNAVAILABLE"}


def test_unavailable_authenticator_is_503() -> None:
    with TestClient(api.create_app()) as client:
        result = client.get("/overview", headers={"Authorization": "Bearer valid"})
    assert result.status_code == 503 and result.json() == {
        "detail": "DSS_OIDC_UNAVAILABLE"
    }


@pytest.mark.parametrize("mode", ["timeout", "duplicate", "missing", "disconnect"])
def test_bounded_asgi_body_cannot_reach_command(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = FixtureRepository()
    app = api.create_app(cast(Repository, fixture), FixtureAuthenticator())
    monkeypatch.setattr(api, "BODY_TIMEOUT_SECONDS", 0.01)
    messages: list[Message] = []

    async def exercise() -> None:
        async def receive() -> Message:
            if mode == "timeout":
                await asyncio.Event().wait()
            if mode == "disconnect":
                return {"type": "http.disconnect"}
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(message: Message) -> None:
            messages.append(message)

        headers = [(b"authorization", b"Bearer valid")]
        if mode != "missing":
            headers.append((b"content-length", b"2"))
        if mode == "duplicate":
            headers.append((b"content-length", b"2"))
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/processes/worker/commands",
                "raw_path": b"/processes/worker/commands",
                "query_string": b"",
                "headers": headers,
                "server": ("unit.invalid", 80),
                "client": ("127.0.0.1", 1),
            },
            receive,
            send,
        )

    asyncio.run(exercise())
    assert messages[0]["status"] == (408 if mode == "timeout" else 400)
    assert fixture.calls == []
