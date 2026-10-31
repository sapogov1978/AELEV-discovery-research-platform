"""Render only public, installation-specific UI settings beside immutable images."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from .installation_files import atomic


def public_url(value: str, *, origin_only: bool = False) -> str:
    if len(value) > 2048 or re.search(r"[\s\\\"'<>;{}]", value):
        raise ValueError("ASC_UI_CONFIG_ADDRESS_INVALID")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError("ASC_UI_CONFIG_ADDRESS_INVALID") from None
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.scheme not in {"http", "https"}
        or (
            url.scheme == "http"
            and url.hostname not in {"localhost", "127.0.0.1", "::1"}
        )
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("ASC_UI_CONFIG_ADDRESS_INVALID")
    origin = url.scheme + "://" + url.netloc
    if origin_only and value != origin:
        raise ValueError("ASC_UI_CONFIG_ORIGIN_INVALID")
    return origin


def ui_files(values: dict[str, str], template: str) -> dict[str, bytes]:
    """Compile only public UI bytes without changing a filesystem."""
    identity = values["AELEV_ASC_UI_IDENTITY_URL"]
    shell = values["AELEV_ASC_PLATFORM_UI_ORIGIN"]
    identity_origin = public_url(identity)
    public_url(shell, origin_only=True)
    realm = values["AELEV_ASC_UI_IDENTITY_REALM"]
    client = values["AELEV_ASC_UI_OIDC_CLIENT_ID"]
    if (
        re.fullmatch(r"[A-Za-z0-9_-]{1,128}", realm) is None
        or re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", client) is None
    ):
        raise ValueError("ASC_UI_CONFIG_IDENTITY_INVALID")
    if any(
        template.count(marker) < 1
        for marker in ("__KEYCLOAK_ORIGIN__", "__PLATFORM_UI_ORIGIN__")
    ):
        raise ValueError("ASC_UI_CONFIG_TEMPLATE_INVALID")
    config = {
        "owner": "advance-screening",
        "schema_version": 1,
        "keycloak_url": identity,
        "keycloak_realm": realm,
        "keycloak_client_id": client,
        "platform_ui_origin": shell,
    }
    nginx = template.replace("__KEYCLOAK_ORIGIN__", identity_origin).replace(
        "__PLATFORM_UI_ORIGIN__", shell
    )
    return {
        "nginx/default.conf": nginx.encode(),
        "public/runtime-config.json": json.dumps(
            config, ensure_ascii=False, sort_keys=True
        ).encode(),
    }


def render_ui(values: dict[str, str], root: Path, template: str) -> None:
    """Deliver the same compiled public files atomically."""
    for name, raw in ui_files(values, template).items():
        atomic(root / name, raw, 0o644)
