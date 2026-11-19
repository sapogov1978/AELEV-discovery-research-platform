"""Publish the owner-controlled Advance Screening UI and technical state."""

from __future__ import annotations

import json
import os
import ssl
import urllib.request
from typing import cast
from urllib.parse import urlsplit

from aelev_platform_ui_client import Settings, aggregate, observe, run

from .operator_network import https_origin

PREFIX = "AELEV_ASC_PRESENTATION_"
COMPONENTS = {
    "api-storage": {"ru": "API и собственное хранилище", "en": "API and owned storage"},
    "model-connector": {"ru": "Вычислительная модель", "en": "Compute model"},
    "ui": {"ru": "Операторский интерфейс", "en": "Operator interface"},
    "publisher": {"ru": "Издатель состояния", "en": "Status publisher"},
}


def description(cfg: Settings) -> bytes:
    """Return the exact functional-module declaration owned by this service."""
    revision = int(os.environ[PREFIX + "UI_DESCRIPTION_REVISION"])
    if not 1 <= revision <= 9223372036854775807:
        raise ValueError("ASC_UI_REVISION_INVALID")
    ui_url = (
        os.environ[PREFIX + "UI_PUBLIC_URL"].rstrip("/") + "/?revision=" + str(revision)
    )
    swagger_url = os.environ[PREFIX + "UI_SWAGGER_URL"]
    return json.dumps(
        {
            "schema_version": 1,
            "module_id": cfg.module_id,
            "revision": revision,
            "service_kind": "FUNCTIONAL",
            "navigation_order": 500,
            "title": {"ru": "Продвинутый отсев", "en": "Advanced screening"},
            "sections": [
                {
                    "id": "overview",
                    "title": {"ru": "Обзор", "en": "Overview"},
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


def network_mode() -> bool:
    """A partial routed configuration must never fall back to private aliases."""
    return os.environ.get("AELEV_ASC_ENVIRONMENT", "local") != "local" or any(
        os.environ.get(PREFIX + kind + "_PROBE_" + field, "").strip()
        for kind in ("API", "MODEL", "UI")
        for field in ("URL", "CA_FILE")
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("ASC_PROBE_REDIRECT_REFUSED")


def _response(
    url: str, timeout: int, *, ca_file: str | None = None
) -> tuple[int, bytes]:
    if urlsplit(url).scheme != ("http" if ca_file is None else "https"):
        raise ValueError("ASC_PROBE_SCHEME_INVALID")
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
    with urllib.request.build_opener(*handlers).open(url, timeout=timeout) as response:
        return response.status, response.read(1025)


def _http_state(
    url: str, expected: bytes, timeout: int, *, ca_file: str | None = None
) -> str:
    status, body = _response(url, timeout, ca_file=ca_file)
    return (
        "ONLINE"
        if status == 200 and body == expected and len(body) <= 1024
        else "UNKNOWN"
    )


def _model_state(url: str, timeout: int, *, ca_file: str | None = None) -> str:
    status, body = _response(url, timeout, ca_file=ca_file)
    if status != 200 or len(body) > 1024:
        return "UNKNOWN"
    decoded = cast(object, json.loads(body))
    value = cast(dict[str, object], decoded) if isinstance(decoded, dict) else None
    if (
        value is None
        or value.get("owner") != "advance-screening"
        or value.get("state") not in {"ONLINE", "OFFLINE", "UNKNOWN"}
    ):
        return "UNKNOWN"
    state = value["state"]
    return state if isinstance(state, str) else "UNKNOWN"


def _probe_state(component: str, path: str, expected: bytes, timeout: int) -> str:
    prefix = PREFIX + component + "_PROBE_"
    url = os.environ.get(prefix + "URL", "").strip()
    ca_file = os.environ.get(prefix + "CA_FILE", "").strip()
    selected_ca: str | None = ca_file
    if not url and not ca_file and not network_mode():
        role = "ui" if component == "UI" else "api"
        url = f"http://advance-screening-{role}:8080{path}"
        selected_ca = None
    else:
        if not url.endswith(path) or not ca_file:
            raise ValueError("ASC_PROBE_HTTPS_REQUIRED")
        origin, _ = https_origin(url[: -len(path)])
        url = origin + path
    if component == "MODEL":
        return _model_state(url, timeout, ca_file=selected_ca)
    return _http_state(url, expected, timeout, ca_file=selected_ca)


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    """Probe explicit routed endpoints and retain the owned connector observation."""
    observations = [
        observe(
            "api-storage",
            lambda: _probe_state(
                "API",
                "/readyz",
                b'{"status":"ready"}',
                cfg.timeout,
            ),
        ),
        observe(
            "model-connector",
            lambda: _probe_state(
                "MODEL",
                "/internal/modelz",
                b"",
                cfg.timeout,
            ),
        ),
        observe(
            "ui",
            lambda: _probe_state(
                "UI",
                "/healthz",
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
        "advance-screening-status",
        description(settings),
        lambda: probe(settings),
    )
