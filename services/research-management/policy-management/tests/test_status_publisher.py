from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aelev_platform_ui_client import Settings

from policy_management import status_publisher


def settings() -> Settings:
    return Settings(
        ui_url="https://shell.example",
        identity_url="https://identity.example",
        realm="aelev",
        client_id="policy-management-status",
        audience="platform-ui",
        module_id="869c8369-83b8-498d-976e-77e83b920457",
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
    monkeypatch.setenv(prefix + "UI_PUBLIC_URL", "https://pms.example")
    monkeypatch.setenv(prefix + "UI_SWAGGER_URL", "https://pms-api.example/docs")

    value = json.loads(status_publisher.description(settings()))

    assert value["service_kind"] == "FUNCTIONAL"
    assert value["navigation_order"] == 100
    assert value["sections"] == [
        {
            "id": "policies",
            "title": {"en": "Policies", "ru": "Политики"},
            "url": "https://pms.example/",
        }
    ]
    assert [item["id"] for item in value["components"]] == [
        "api-storage",
        "ui",
        "publisher",
    ]


def test_probe_uses_owner_unique_aliases_and_canonical_probe_bodies(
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
        body = b'{"status":"ok"}' if "-ui:" in url else b'{"status":"ready"}'
        return Response(body)

    def build_opener(*_handlers: object) -> SimpleNamespace:
        return SimpleNamespace(open=open_url)

    monkeypatch.setattr(
        status_publisher.urllib.request,
        "build_opener",
        build_opener,
    )

    state, observations = status_publisher.probe(settings())

    assert state == "ONLINE"
    assert [item["state"] for item in observations] == ["ONLINE", "ONLINE"]
    assert requested == [
        "http://policy-management-api:8080/readyz",
        "http://policy-management-ui:8080/healthz",
    ]
