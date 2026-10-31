"""Storage failures are explicit and bounded, never successful stale counts."""

import asyncio
import json
from typing import Any, cast
from unittest.mock import Mock

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as StorageTimeoutError

from base_screening.api import create_api
from base_screening.auth import OperatorIdentity
from base_screening.overview_cache import OverviewCache, OverviewUnavailable
from base_screening.repository import Repository


@pytest.mark.parametrize(
    "failure",
    [
        OperationalError("SELECT private", {}, RuntimeError("private credentials")),
        InterfaceError("SELECT private", {}, RuntimeError("private credentials")),
        StorageTimeoutError("private credentials"),
    ],
)
def test_failed_refresh_does_not_serve_stale_counts_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(
        "base_screening.overview_cache.time.monotonic", lambda: clock[0]
    )
    reader = Mock(side_effect=[{"count": 1}, failure, {"count": 2}])
    cache = OverviewCache(reader, ttl_seconds=30)
    assert json.loads(cache.get()) == {"count": 1}
    clock[0] += 31
    for _ in range(10):
        with pytest.raises(OverviewUnavailable) as unavailable:
            cache.get()
        assert "private" not in str(unavailable.value)
    assert reader.call_count == 2
    clock[0] += OverviewUnavailable.retry_after
    assert json.loads(cache.get()) == {"count": 2}
    assert reader.call_count == 3


def _unavailable_api() -> Any:
    repository = Mock(spec=Repository)
    repository._engine = Mock()
    repository.processes = Mock()
    repository.overview.side_effect = StorageTimeoutError("private database address")
    authenticator = Mock()
    authenticator.authenticate.return_value = OperatorIdentity(
        "test-operator", frozenset({"discovery.web.operator"})
    )
    return create_api(
        cast(Repository, repository),
        authenticator=authenticator,
        oidc_issuer="https://identity.invalid/realms/test",
        oidc_client_id="test",
    )


def test_http_unavailability_is_503_and_keeps_authorization() -> None:
    api = _unavailable_api()
    client = TestClient(api)
    assert client.get("/overview").status_code == 401
    for path in ("/overview", "/metrics"):
        response = client.get(path, headers={"Authorization": "Bearer test-only"})
        assert response.status_code == 503
        assert response.headers["retry-after"] == "2"
        assert response.json() == {
            "detail": "Обзор временно недоступен. Повторите запрос позже."
        }
        assert "private" not in response.text
    assert "503" in api.openapi()["paths"]["/overview"]["get"]["responses"]
    client.close()


def test_sse_reports_unavailability_without_fake_overview() -> None:
    api = _unavailable_api()
    route = next(
        route
        for route in api.routes
        if isinstance(route, APIRoute) and route.path == "/events"
    )

    class ConnectedRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def read() -> None:
        response = await route.endpoint(ConnectedRequest())
        body = response.body_iterator
        assert await anext(body) == ": connected\n\n"
        frame = await anext(body)
        assert frame == (
            'event: error\ndata: {"code":"OVERVIEW_UNAVAILABLE","retry_after":2}\n\n'
        )
        await body.aclose()

    asyncio.run(read())


def test_sse_republishes_unchanged_snapshot_after_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = '{"queue":{"depth":7}}'
    monkeypatch.setattr(
        OverviewCache,
        "get",
        Mock(side_effect=[payload, OverviewUnavailable(), payload]),
    )

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("base_screening.api.asyncio.sleep", no_sleep)
    api = _unavailable_api()
    route = next(
        route
        for route in api.routes
        if isinstance(route, APIRoute) and route.path == "/events"
    )

    class ConnectedRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def read() -> None:
        response = await route.endpoint(ConnectedRequest())
        body = response.body_iterator
        assert await anext(body) == ": connected\n\n"
        assert await anext(body) == f"event: overview\ndata: {payload}\n\n"
        assert str(await anext(body)).startswith("event: error\n")
        assert await anext(body) == f"event: overview\ndata: {payload}\n\n"
        await body.aclose()

    asyncio.run(read())
