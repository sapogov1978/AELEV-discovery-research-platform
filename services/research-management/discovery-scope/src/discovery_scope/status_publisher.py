"""Publish only Discovery Scope presentation and owner-local state."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import cast

from aelev_platform_ui_client import Settings, aggregate, observe, run

PREFIX = "AELEV_DSC_PRESENTATION_"


def description(cfg: Settings) -> bytes:
    revision = int(os.environ[PREFIX + "UI_DESCRIPTION_REVISION"])
    ui_url = (
        os.environ[PREFIX + "UI_PUBLIC_URL"].rstrip("/") + "/?revision=" + str(revision)
    )
    return json.dumps(
        {
            "schema_version": 1,
            "module_id": cfg.module_id,
            "revision": revision,
            "service_kind": "FUNCTIONAL",
            "navigation_order": 500,
            "title": {"ru": "Область исследования", "en": "Research scope"},
            "sections": [
                {
                    "id": "overview",
                    "title": {"ru": "Настройка", "en": "Configuration"},
                    "url": ui_url,
                }
            ],
            "components": [
                {
                    "id": "api",
                    "title": {"ru": "API и список целей", "en": "API and targets"},
                },
                {
                    "id": "outbox",
                    "title": {"ru": "Публикация в Kafka", "en": "Kafka publication"},
                },
                {
                    "id": "ui",
                    "title": {"ru": "Операторский интерфейс", "en": "Operator UI"},
                },
                {
                    "id": "publisher",
                    "title": {"ru": "Издатель состояния", "en": "Status publisher"},
                },
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _probe(url: str, expected: bytes, timeout: int) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return (
            "ONLINE"
            if response.status == 200 and response.read(1025) == expected
            else "UNKNOWN"
        )


def _outbox_state(timeout: int) -> str:
    with urllib.request.urlopen(
        "http://discovery-scope-api:8080/internal/statusz", timeout=timeout
    ) as response:
        loaded = cast(object, json.loads(response.read(1025)))
    if not isinstance(loaded, dict):
        return "UNKNOWN"
    value = cast(dict[str, object], loaded)
    if value.get("outbox") not in {"ONLINE", "OFFLINE"}:
        return "UNKNOWN"
    return cast(str, value["outbox"])


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    observations = [
        observe(
            "api",
            lambda: _probe(
                "http://discovery-scope-api:8080/readyz",
                b'{"status":"ready"}',
                cfg.timeout,
            ),
        ),
        observe(
            "ui",
            lambda: _probe(
                "http://discovery-scope-ui:8080/healthz",
                b'{"status":"ok"}',
                cfg.timeout,
            ),
        ),
        observe("outbox", lambda: _outbox_state(cfg.timeout)),
    ]
    return aggregate(observations), observations


if __name__ == "__main__":
    settings = Settings.environment(PREFIX)
    run(
        settings,
        "discovery-scope-status",
        description(settings),
        lambda: probe(settings),
    )
