"""Publish only Deep Screening presentation and technical state."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import cast

from aelev_platform_ui_client import Settings, aggregate, observe, run

PREFIX = "AELEV_DSS_PRESENTATION_"
COMPONENTS = {
    "api-storage": {
        "ru": "API и собственное хранилище",
        "en": "API and owned storage",
    },
    "model-connector": {"ru": "Вычислительная модель", "en": "Compute model"},
    "ui": {"ru": "Операторский интерфейс", "en": "Operator interface"},
    "publisher": {"ru": "Издатель состояния", "en": "Status publisher"},
}


def description(cfg: Settings) -> bytes:
    """Return this owner's exact functional-module declaration."""
    revision = int(os.environ[PREFIX + "UI_DESCRIPTION_REVISION"])
    if not 1 <= revision <= 9223372036854775807:
        raise ValueError("DSS_UI_REVISION_INVALID")
    ui_url = (
        os.environ[PREFIX + "UI_PUBLIC_URL"].rstrip("/") + "/?revision=" + str(revision)
    )
    return json.dumps(
        {
            "schema_version": 1,
            "module_id": cfg.module_id,
            "revision": revision,
            "service_kind": "FUNCTIONAL",
            "navigation_order": 2147483647,
            "title": {"ru": "Глубокий скрининг", "en": "Deep screening"},
            "sections": [
                {
                    "id": "overview",
                    "title": {"ru": "Обзор", "en": "Overview"},
                    "url": ui_url,
                }
            ],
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


def _model_state(url: str, timeout: int) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        body = response.read(1025)
        if response.status != 200 or len(body) > 1024:
            return "UNKNOWN"
        decoded = cast(object, json.loads(body))
        value = cast(dict[str, object], decoded) if isinstance(decoded, dict) else None
        if (
            value is None
            or value.get("owner") != "deep-screening"
            or value.get("state") not in {"ONLINE", "OFFLINE", "UNKNOWN"}
        ):
            return "UNKNOWN"
        state = value["state"]
        return state if isinstance(state, str) else "UNKNOWN"


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    """Probe only owner-private endpoints, without discovering peers."""
    observations = [
        observe(
            "api-storage",
            lambda: _http_state(
                "http://deep-screening-api:8080/readyz",
                b'{"status":"ready"}',
                cfg.timeout,
            ),
        ),
        observe(
            "model-connector",
            lambda: _model_state(
                "http://deep-screening-api:8080/internal/modelz",
                cfg.timeout,
            ),
        ),
        observe(
            "ui",
            lambda: _http_state(
                "http://deep-screening-ui:8080/healthz",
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
        "deep-screening-status",
        description(settings),
        lambda: probe(settings),
    )
