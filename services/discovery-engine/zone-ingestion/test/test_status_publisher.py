from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aelev_platform_ui_client import Settings

from zone_ingestion import status_publisher


def settings() -> Settings:
    return Settings(
        ui_url="https://shell.example",
        identity_url="https://identity.example",
        realm="aelev",
        client_id="zone-ingestion-status",
        audience="platform-ui",
        module_id="890ac73a-f08a-4c7c-b3db-e49e350e306b",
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
    monkeypatch.setenv(prefix + "UI_PUBLIC_URL", "http://127.0.0.1:18083")
    monkeypatch.setenv(prefix + "UI_SWAGGER_URL", "http://127.0.0.1:18181/docs")

    value = json.loads(status_publisher.description(settings()))

    assert value["service_kind"] == "FUNCTIONAL"
    assert value["navigation_order"] == 300
    assert value["sections"] == [
        {
            "id": "zones",
            "title": {"en": "Zones", "ru": "Зоны"},
            "url": "http://127.0.0.1:18083/?revision=1",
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

    monkeypatch.setattr(status_publisher.urllib.request, "build_opener", build_opener)

    state, observations = status_publisher.probe(settings())

    assert state == "ONLINE"
    assert [item["state"] for item in observations] == ["ONLINE", "ONLINE"]
    assert requested == [
        "http://zone-ingestion-api:8080/readyz",
        "http://zone-ingestion-ui:8080/healthz",
    ]


def test_partial_network_configuration_cannot_hide_missing_ingress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = status_publisher.PREFIX
    monkeypatch.setenv(prefix + "UI_DESCRIPTION_REVISION", "12")
    monkeypatch.setenv(prefix + "UI_PUBLIC_URL", "https://zone.example")
    monkeypatch.setenv(prefix + "UI_SWAGGER_URL", "https://zone-operator.example/docs")
    monkeypatch.setenv(prefix + "API_PROBE_URL", "https://zone-api.example/readyz")
    monkeypatch.setenv(prefix + "API_PROBE_CA_FILE", "/own-api-ca")
    requested: list[str] = []

    def probe(
        url: str, _expected: bytes, _timeout: int, *, ca_file: str | None = None
    ) -> str:
        assert ca_file == "/own-api-ca" and url.startswith("https://")
        requested.append(url)
        return "ONLINE"

    monkeypatch.setattr(status_publisher, "_http_state", probe)
    declaration = json.loads(status_publisher.description(settings()))
    assert declaration["revision"] == 12
    assert declaration["components"][-1]["id"] == "operator-ingress"
    state, observations = status_publisher.probe(settings())
    assert state == "UNKNOWN"
    assert [(item["id"], item["state"]) for item in observations] == [
        ("api-storage", "ONLINE"),
        ("ui", "UNKNOWN"),
        ("operator-ingress", "UNKNOWN"),
    ]
    assert requested == ["https://zone-api.example/readyz"]


def test_full_network_observes_each_exact_endpoint_with_its_own_ca(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = status_publisher.PREFIX
    expected: dict[str, str] = {}
    for kind, path in (
        ("API", "/readyz"),
        ("UI", "/healthz"),
        ("OPERATOR", "/healthz"),
    ):
        url = f"https://zone-{kind.lower()}.example:18443{path}"
        ca = f"/own-{kind.lower()}-ca"
        monkeypatch.setenv(prefix + kind + "_PROBE_URL", url)
        monkeypatch.setenv(prefix + kind + "_PROBE_CA_FILE", ca)
        expected[url] = ca
    requested: list[str] = []

    def probe(
        url: str, body: bytes, timeout: int, *, ca_file: str | None = None
    ) -> str:
        assert ca_file == expected[url] and timeout == 5
        assert body == (
            b'{"status":"ready"}' if url.endswith("/readyz") else b'{"status":"ok"}'
        )
        requested.append(url)
        return "ONLINE" if "-operator." not in url else "UNKNOWN"

    monkeypatch.setattr(status_publisher, "_http_state", probe)
    state, observations = status_publisher.probe(settings())
    assert state == "UNKNOWN"
    assert observations[-1]["id"] == "operator-ingress"
    assert observations[-1]["state"] == "UNKNOWN"
    assert requested == list(expected)
