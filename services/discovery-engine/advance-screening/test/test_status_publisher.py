"""Technical presentation must expose the owned model connector."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from aelev_platform_ui_client import Settings

from advance_screening import status_publisher
from advance_screening.api import model_component_state


def settings() -> Settings:
    return Settings(
        ui_url="https://platform.invalid",
        identity_url="https://identity.invalid",
        realm="aelev",
        client_id="advance-screening-status",
        audience="platform-ui",
        module_id="44a61aa9-47f9-44d8-b4fc-7bc70190344b",
        interval=30,
        timeout=5,
        secret_root=Path("/not-read"),
        state_path=Path("/not-read/outbox.sqlite"),
    )


class Response(io.BytesIO):
    status = 200

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def test_description_declares_navigation_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION", "10")
    monkeypatch.setenv("AELEV_ASC_PRESENTATION_UI_PUBLIC_URL", "http://127.0.0.1:18085")
    monkeypatch.setenv(
        "AELEV_ASC_PRESENTATION_UI_SWAGGER_URL", "http://127.0.0.1:18183/docs"
    )

    value = json.loads(status_publisher.description(settings()))

    assert value["service_kind"] == "FUNCTIONAL"
    assert value["navigation_order"] == 500


def test_model_component_state_distinguishes_stopped_from_unknown() -> None:
    assert model_component_state({"status": "ADMITTED", "blocker": None}) == "ONLINE"
    assert (
        model_component_state(
            {"status": "BLOCKED", "blocker": "ASC_QWEN_HOST_STATUS_UNAVAILABLE"}
        )
        == "OFFLINE"
    )
    assert (
        model_component_state({"status": "BLOCKED", "blocker": "ASC_QWEN_HOST_STOPPED"})
        == "OFFLINE"
    )
    assert (
        model_component_state(
            {"status": "UNAVAILABLE", "blocker": "ASC_WORKER_UNAVAILABLE"}
        )
        == "UNKNOWN"
    )


def test_model_probe_accepts_only_owned_bounded_state() -> None:
    payload = json.dumps(
        {"owner": "advance-screening", "state": "OFFLINE"},
        separators=(",", ":"),
    ).encode()
    with patch.object(
        status_publisher.urllib.request, "urlopen", return_value=Response(payload)
    ):
        assert (
            status_publisher._model_state(  # pyright: ignore[reportPrivateUsage]
                "http://owner.invalid/internal/modelz", 5
            )
            == "OFFLINE"
        )


def test_probe_includes_model_connector() -> None:
    with (
        patch.object(status_publisher, "_http_state", return_value="ONLINE"),
        patch.object(status_publisher, "_model_state", return_value="OFFLINE"),
    ):
        state, components = status_publisher.probe(settings())
    assert state == "OFFLINE"
    assert [item["id"] for item in components] == [
        "api-storage",
        "model-connector",
        "ui",
    ]
