"""Owner-only Platform UI declaration and state probes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from aelev_platform_ui_client import Settings

from deep_screening import status_publisher


def settings() -> Settings:
    return Settings(
        ui_url="https://platform.invalid",
        identity_url="https://identity.invalid",
        realm="aelev",
        client_id="deep-screening-status",
        audience="platform-ui",
        module_id="2a97e859-69f0-47cf-8d56-0048aaabda79",
        interval=30,
        timeout=5,
        secret_root=Path("/not-read"),
        state_path=Path("/not-read/outbox.sqlite"),
    )


def test_description_declares_only_owner_controlled_functional_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_PRESENTATION_UI_DESCRIPTION_REVISION", "7")
    monkeypatch.setenv("AELEV_DSS_PRESENTATION_UI_PUBLIC_URL", "http://127.0.0.1:18086")

    value = json.loads(status_publisher.description(settings()))

    assert value == {
        "schema_version": 1,
        "module_id": "2a97e859-69f0-47cf-8d56-0048aaabda79",
        "revision": 7,
        "service_kind": "FUNCTIONAL",
        "navigation_order": 2147483647,
        "title": {"ru": "Глубокий скрининг", "en": "Deep screening"},
        "sections": [
            {
                "id": "overview",
                "title": {"ru": "Обзор", "en": "Overview"},
                "url": "http://127.0.0.1:18086/?revision=7",
            }
        ],
        "components": [
            {
                "id": "api-storage",
                "title": {
                    "ru": "API и собственное хранилище",
                    "en": "API and owned storage",
                },
            },
            {
                "id": "model-connector",
                "title": {
                    "ru": "Вычислительная модель",
                    "en": "Compute model",
                },
            },
            {
                "id": "ui",
                "title": {"ru": "Операторский интерфейс", "en": "Operator interface"},
            },
            {
                "id": "publisher",
                "title": {"ru": "Издатель состояния", "en": "Status publisher"},
            },
        ],
    }


def test_probe_uses_only_owner_private_endpoints() -> None:
    observed: list[tuple[str, bytes, int]] = []
    model_observed: list[tuple[str, int]] = []

    def probe(url: str, expected: bytes, timeout: int) -> str:
        observed.append((url, expected, timeout))
        return "ONLINE"

    def model_probe(url: str, timeout: int) -> str:
        model_observed.append((url, timeout))
        return "ONLINE"

    with (
        patch.object(status_publisher, "_http_state", Mock(side_effect=probe)),
        patch.object(status_publisher, "_model_state", Mock(side_effect=model_probe)),
    ):
        state, components = status_publisher.probe(settings())

    assert state == "ONLINE"
    assert [component["id"] for component in components] == [
        "api-storage",
        "model-connector",
        "ui",
    ]
    assert observed == [
        (
            "http://deep-screening-api:8080/readyz",
            b'{"status":"ready"}',
            5,
        ),
        (
            "http://deep-screening-ui:8080/healthz",
            b'{"status":"ok"}',
            5,
        ),
    ]
    assert model_observed == [("http://deep-screening-api:8080/internal/modelz", 5)]
