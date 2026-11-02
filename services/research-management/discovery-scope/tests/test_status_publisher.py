"""Owner-only Platform UI declaration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aelev_platform_ui_client import Settings

from discovery_scope import status_publisher


def test_description_declares_every_published_component(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSC_PRESENTATION_UI_DESCRIPTION_REVISION", "2")
    monkeypatch.setenv("AELEV_DSC_PRESENTATION_UI_PUBLIC_URL", "http://127.0.0.1:18089")
    settings = Settings(
        ui_url="https://platform.invalid",
        identity_url="https://identity.invalid",
        realm="aelev",
        client_id="discovery-scope-status",
        audience="platform-ui",
        module_id="5d9dd395-bd9e-44e4-a41c-1c28336f862b",
        interval=30,
        timeout=5,
        secret_root=Path("/not-read"),
        state_path=Path("/not-read/outbox.sqlite"),
    )

    value = json.loads(status_publisher.description(settings))

    assert value["revision"] == 2
    assert value["navigation_order"] == 200
    assert [component["id"] for component in value["components"]] == [
        "api",
        "outbox",
        "ui",
        "publisher",
    ]
