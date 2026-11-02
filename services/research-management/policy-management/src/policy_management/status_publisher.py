"""Publish the owner's functional UI declaration and technical state."""

from __future__ import annotations

import json
import os
import urllib.request

from aelev_platform_ui_client import Settings, aggregate, observe, run

PREFIX = "AELEV_PMS_PRESENTATION_"
COMPONENTS = {
    "api-storage": {"ru": "API и собственное хранилище", "en": "API and owned storage"},
    "ui": {"ru": "Операторский интерфейс", "en": "Operator interface"},
    "publisher": {"ru": "Издатель состояния", "en": "Status publisher"},
}


def description(cfg: Settings) -> bytes:
    """Return the exact owner-controlled functional module declaration."""
    revision = int(os.environ[PREFIX + "UI_DESCRIPTION_REVISION"])
    if not 1 <= revision <= 9223372036854775807:
        raise ValueError("PMS_UI_REVISION_INVALID")
    ui_url = os.environ[PREFIX + "UI_PUBLIC_URL"].rstrip("/") + "/"
    swagger_url = os.environ[PREFIX + "UI_SWAGGER_URL"]
    return json.dumps(
        {
            "schema_version": 1,
            "module_id": cfg.module_id,
            "revision": revision,
            "service_kind": "FUNCTIONAL",
            "navigation_order": 100,
            "title": {
                "ru": "Управление политикой",
                "en": "Policy management",
            },
            "sections": [
                {
                    "id": "policies",
                    "title": {"ru": "Политики", "en": "Policies"},
                    "url": ui_url,
                }
            ],
            "swagger_url": swagger_url,
            "components": [
                {"id": component, "title": title}
                for component, title in COMPONENTS.items()
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _http_state(url: str, expected: bytes, timeout: int) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        body = response.read(1025)
        return (
            "ONLINE"
            if response.status == 200 and body == expected and len(body) <= 1024
            else "UNKNOWN"
        )


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    """Probe only owner-private local endpoints without Docker discovery."""
    observations = [
        observe(
            "api-storage",
            lambda: _http_state(
                "http://policy-management-api:8080/readyz",
                b'{"status":"ready"}',
                cfg.timeout,
            ),
        ),
        observe(
            "ui",
            lambda: _http_state(
                "http://policy-management-ui:8080/healthz",
                b'{"status":"ok"}',
                cfg.timeout,
            ),
        ),
    ]
    return aggregate(observations), observations


if __name__ == "__main__":
    settings = Settings.environment(PREFIX)
    run(
        settings,
        "policy-management-status",
        description(settings),
        lambda: probe(settings),
    )
