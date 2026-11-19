"""Publish the owner-controlled Zone Ingestion UI and technical state."""

from __future__ import annotations

import json
import os
import ssl
import urllib.request
from urllib.parse import urlsplit

from aelev_platform_ui_client import Settings, aggregate, observe, run

from .operator_network import https_origin

PREFIX = "AELEV_ZIS_PRESENTATION_"
COMPONENTS = {
    "api-storage": {"ru": "API и собственное хранилище", "en": "API and owned storage"},
    "ui": {"ru": "Операторский интерфейс", "en": "Operator interface"},
    "publisher": {"ru": "Издатель состояния", "en": "Status publisher"},
}


def network_mode() -> bool:
    """A partial network configuration must never look like local success."""
    return os.environ.get("AELEV_ZIS_ENVIRONMENT", "local") != "local" or any(
        os.environ.get(PREFIX + kind + "_PROBE_" + field, "").strip()
        for kind in ("API", "UI", "OPERATOR")
        for field in ("URL", "CA_FILE")
    )


def description(cfg: Settings) -> bytes:
    """Return the exact functional-module declaration owned by this service."""
    revision = int(os.environ[PREFIX + "UI_DESCRIPTION_REVISION"])
    if not 1 <= revision <= 9223372036854775807:
        raise ValueError("ZIS_UI_REVISION_INVALID")
    ui_url = (
        os.environ[PREFIX + "UI_PUBLIC_URL"].rstrip("/") + "/?revision=" + str(revision)
    )
    swagger_url = os.environ[PREFIX + "UI_SWAGGER_URL"]
    components = dict(COMPONENTS)
    if network_mode():
        components["operator-ingress"] = {
            "ru": "Операторский шлюз",
            "en": "Operator ingress",
        }
    return json.dumps(
        {
            "schema_version": 1,
            "module_id": cfg.module_id,
            "revision": revision,
            "service_kind": "FUNCTIONAL",
            "navigation_order": 300,
            "title": {"ru": "Загрузка зон", "en": "Zone ingestion"},
            "sections": [
                {
                    "id": "zones",
                    "title": {"ru": "Зоны", "en": "Zones"},
                    "url": ui_url,
                }
            ],
            "swagger_url": swagger_url,
            "components": [
                {"id": component, "title": title}
                for component, title in components.items()
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("ZIS_PROBE_REDIRECT_REFUSED")


def _http_state(
    url: str, expected: bytes, timeout: int, *, ca_file: str | None = None
) -> str:
    if urlsplit(url).scheme != ("http" if ca_file is None else "https"):
        raise ValueError("ZIS_PROBE_SCHEME_INVALID")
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
    if not url and not ca_file and not network_mode() and component in {"API", "UI"}:
        return _http_state(
            f"http://zone-ingestion-{component.lower()}:8080{path}", expected, timeout
        )
    if not url.endswith(path) or not ca_file:
        raise ValueError("ZIS_PROBE_HTTPS_REQUIRED")
    origin, _ = https_origin(url[: -len(path)])
    return _http_state(origin + path, expected, timeout, ca_file=ca_file)


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    """Observe exact routed endpoints or the separate limited local profile."""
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
    if network_mode():
        observations.append(
            observe(
                "operator-ingress",
                lambda: _probe_state(
                    "OPERATOR", "/healthz", b'{"status":"ok"}', cfg.timeout
                ),
            )
        )
    return aggregate(observations), observations


if __name__ == "__main__":
    settings = Settings.environment(PREFIX)
    run(
        settings,
        "zone-ingestion-status",
        description(settings),
        lambda: probe(settings),
    )
