from __future__ import annotations

import json
from pathlib import Path

import pytest
from aelev_platform_ui_client import Settings

from base_screening import status_publisher


def _settings() -> Settings:
    return Settings(
        ui_url="https://shell.example",
        identity_url="https://identity.example",
        realm="aelev",
        client_id="base-screening-status",
        audience="platform-ui",
        module_id="8c2f7f5b-05b6-4d89-b79a-b5bc83e4150c",
        interval=30,
        timeout=5,
        secret_root=Path("/run/secrets/status"),
        state_path=Path("/var/lib/aelev-status/outbox.sqlite"),
    )


def test_description_is_functional_and_owner_controlled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = status_publisher.PREFIX
    monkeypatch.setenv(prefix + "UI_DESCRIPTION_REVISION", "1")
    monkeypatch.setenv(prefix + "UI_PUBLIC_URL", "http://127.0.0.1:18084")
    monkeypatch.setenv(prefix + "UI_SWAGGER_URL", "http://127.0.0.1:18182/docs")

    value = json.loads(status_publisher.description(_settings()))

    assert value["service_kind"] == "FUNCTIONAL"
    assert value["navigation_order"] == 400
    assert value["title"] == {"en": "Base screening", "ru": "Базовый отсев"}
    assert value["sections"] == [
        {
            "id": "overview",
            "title": {"en": "Overview", "ru": "Обзор"},
            "url": "http://127.0.0.1:18084/?revision=1",
        }
    ]
    assert [item["id"] for item in value["components"]] == [
        "api-storage",
        "ui",
        "publisher",
    ]


def test_probe_uses_owner_unique_network_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []

    class Response:
        status = 200

        def __init__(self, body: bytes) -> None:
            self.body = body

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self, _: int) -> bytes:
            return self.body

    def open_url(url: str, *, timeout: int) -> Response:
        assert timeout == 5
        requested.append(url)
        return Response(b'{"status":"ok"}' if "-ui:" in url else b'{"status":"ready"}')

    class Opener:
        open = staticmethod(open_url)

    def build_opener(*_handlers: object) -> Opener:
        return Opener()

    monkeypatch.setattr(status_publisher.urllib.request, "build_opener", build_opener)

    state, observations = status_publisher.probe(_settings())

    assert state == "ONLINE"
    assert [item["state"] for item in observations] == ["ONLINE", "ONLINE"]
    assert requested == [
        "http://base-screening-api:8080/readyz",
        "http://base-screening-ui:8080/healthz",
    ]
