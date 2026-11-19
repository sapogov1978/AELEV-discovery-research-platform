"""Publish only Discovery Scope presentation and owner-local state."""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from typing import cast

from aelev_platform_ui_client import Settings, aggregate, observe, run

from .operator_network import https_origin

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
            "navigation_order": 200,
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("DSC_PROBE_REDIRECT_REFUSED")


def probe_endpoint(component: str, path: str) -> tuple[str, str | None]:
    prefix = PREFIX + component + "_PROBE_"
    url = os.environ.get(prefix + "URL", "").strip()
    ca_file = os.environ.get(prefix + "CA_FILE", "").strip()
    if not url and not ca_file:
        if os.environ.get("AELEV_DSC_ENVIRONMENT", "local") != "local":
            raise ValueError("DSC_PROBE_HTTPS_REQUIRED")
        return f"http://discovery-scope-{component.lower()}:8080{path}", None
    if not url.endswith(path) or not ca_file:
        raise ValueError("DSC_PROBE_HTTPS_REQUIRED")
    origin, _ = https_origin(url[: -len(path)])
    return origin + path, ca_file


def _fetch(url: str, timeout: int, ca_file: str | None) -> tuple[int, bytes]:
    handlers: list[urllib.request.BaseHandler] = [
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    ]
    if ca_file is not None:
        handlers.append(
            urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile=ca_file)
            )
        )
    opener = urllib.request.build_opener(*handlers)
    try:
        response = opener.open(url, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        status = response.status
        if not isinstance(status, int):
            raise ValueError("DSC_PROBE_HTTP_STATUS_REQUIRED")
        return status, response.read(1025)


def http_probe(component: str, path: str, expected: bytes, timeout: int) -> str:
    url, ca_file = probe_endpoint(component, path)
    status, body = _fetch(url, timeout, ca_file)
    return "ONLINE" if status == 200 and body == expected else "UNKNOWN"


def outbox_state(timeout: int) -> str:
    ready, ca_file = probe_endpoint("API", "/readyz")
    status, body = _fetch(
        ready.removesuffix("/readyz") + "/internal/statusz", timeout, ca_file
    )
    if status != 200 or len(body) > 1024:
        return "UNKNOWN"
    loaded = cast(object, json.loads(body))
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
            lambda: http_probe(
                "API",
                "/readyz",
                b'{"status":"ready"}',
                cfg.timeout,
            ),
        ),
        observe(
            "ui",
            lambda: http_probe(
                "UI",
                "/healthz",
                b'{"status":"ok"}',
                cfg.timeout,
            ),
        ),
        observe("outbox", lambda: outbox_state(cfg.timeout)),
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
