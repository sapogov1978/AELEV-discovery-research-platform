"""Publish the owner's functional UI declaration and technical state."""

from __future__ import annotations

import json
import os
import ssl
import urllib.request
from urllib.parse import urlsplit

from aelev_platform_ui_client import Settings, aggregate, observe, run

from policy_management.operator_network import https_origin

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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("PMS_PROBE_REDIRECT_REFUSED")


def _http_state(
    url: str, expected: bytes, timeout: int, *, ca_file: str | None = None
) -> str:
    if urlsplit(url).scheme != ("http" if ca_file is None else "https"):
        raise ValueError("PMS_PROBE_SCHEME_INVALID")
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
    with opener.open(url, timeout=timeout) as response:
        body = response.read(1025)
        return (
            "ONLINE"
            if response.status == 200 and body == expected and len(body) <= 1024
            else "UNKNOWN"
        )


def _probe_state(component: str, path: str, expected: bytes, timeout: int) -> str:
    prefix = PREFIX + component + "_PROBE_"
    url = os.environ.get(prefix + "URL", "").strip()
    ca_file = os.environ.get(prefix + "CA_FILE", "").strip()
    if not url and not ca_file:
        if os.environ.get("AELEV_PMS_ENVIRONMENT", "local") != "local":
            raise ValueError("PMS_PROBE_HTTPS_REQUIRED")
        legacy = f"http://policy-management-{component.lower()}:8080{path}"
        return _http_state(legacy, expected, timeout)
    if not url.endswith(path) or not ca_file:
        raise ValueError("PMS_PROBE_HTTPS_REQUIRED")
    origin, _ = https_origin(url[: -len(path)])
    return _http_state(origin + path, expected, timeout, ca_file=ca_file)


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    """Observe explicit verified endpoints, or the limited local profile."""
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
        "policy-management-status",
        description(settings),
        lambda: probe(settings),
    )
