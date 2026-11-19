"""Publish only Deep Screening presentation and technical state."""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from typing import cast

from aelev_platform_ui_client import Settings, aggregate, observe, run

from .operator_network import https_origin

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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("DSS_PROBE_REDIRECT_REFUSED")


def probe_endpoint(component: str, path: str) -> tuple[str, str | None]:
    prefix = PREFIX + component + "_PROBE_"
    url = os.environ.get(prefix + "URL", "").strip()
    ca_file = os.environ.get(prefix + "CA_FILE", "").strip()
    if not url and not ca_file:
        if os.environ.get("AELEV_DSS_ENVIRONMENT", "local") != "local":
            raise ValueError("DSS_PROBE_HTTPS_REQUIRED")
        return f"http://deep-screening-{component.lower()}:8080{path}", None
    if not url.endswith(path) or not ca_file:
        raise ValueError("DSS_PROBE_HTTPS_REQUIRED")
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
            raise ValueError("DSS_PROBE_HTTP_STATUS_REQUIRED")
        return status, response.read(1025)


def http_probe(component: str, path: str, expected: bytes, timeout: int) -> str:
    url, ca_file = probe_endpoint(component, path)
    status, body = _fetch(url, timeout, ca_file)
    return "ONLINE" if status == 200 and body == expected else "UNKNOWN"


def model_state(timeout: int) -> str:
    ready, ca_file = probe_endpoint("API", "/readyz")
    status, body = _fetch(
        ready.removesuffix("/readyz") + "/internal/modelz", timeout, ca_file
    )
    if status != 200 or len(body) > 1024:
        return "UNKNOWN"
    decoded = cast(object, json.loads(body))
    value = cast(dict[str, object], decoded) if isinstance(decoded, dict) else None
    if (
        value is None
        or value.get("owner") != "deep-screening"
        or value.get("state") not in {"ONLINE", "OFFLINE", "UNKNOWN"}
    ):
        return "UNKNOWN"
    return cast(str, value["state"])


def probe(cfg: Settings) -> tuple[str, list[dict[str, str]]]:
    observations = [
        observe(
            "api-storage",
            lambda: http_probe("API", "/readyz", b'{"status":"ready"}', cfg.timeout),
        ),
        observe("model-connector", lambda: model_state(cfg.timeout)),
        observe(
            "ui", lambda: http_probe("UI", "/healthz", b'{"status":"ok"}', cfg.timeout)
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
