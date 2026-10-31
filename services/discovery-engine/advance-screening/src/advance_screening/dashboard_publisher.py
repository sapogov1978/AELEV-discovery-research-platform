"""Publish the Advance Screening-owned Grafana dashboard."""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import ssl
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOGGER = logging.getLogger(__name__)


class GrafanaError(RuntimeError):
    """Bounded Grafana API failure without response or secret disclosure."""


def required(name: str) -> str:
    """Return a non-empty required environment value."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def grafana_identifier(value: str) -> str:
    """Validate an owner-scoped Grafana resource identifier."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", value):
        raise ValueError("ASC_GRAFANA_IDENTIFIER_INVALID")
    if value == "aelev-infrastructure":
        raise ValueError("ASC_GRAFANA_INFRASTRUCTURE_UID_RESERVED")
    return value


def grafana_scope(installation_id: str | None = None) -> tuple[str, str]:
    """Keep legacy scope; a new installation has an exact UUID-derived scope."""
    if installation_id is None:
        return "advance-screening", "aelev-advance-screening"
    parsed = uuid.UUID(installation_id)
    if str(parsed) != installation_id or parsed.int == 0:
        raise ValueError("ASC_GRAFANA_INSTALLATION_ID_INVALID")
    return "asc-" + parsed.hex, "asc-ui-" + parsed.hex


def _private_secret(path: Path) -> str:
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o027:
        raise RuntimeError("ASC_GRAFANA_TOKEN_FILE_INSECURE")
    value = path.read_text(encoding="utf-8").strip()
    if not value or any(character.isspace() for character in value):
        raise RuntimeError("ASC_GRAFANA_TOKEN_INVALID")
    return value


class GrafanaClient:
    """Small HTTPS client restricted to one dashboard publication."""

    def __init__(self, origin: str, ca_file: Path, token: str) -> None:
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("ASC_GRAFANA_HTTPS_ORIGIN_REQUIRED")
        self.host = parsed.hostname
        self.port = parsed.port or 443
        self.authorization = "Bearer " + token
        self.context = ssl.create_default_context(cafile=str(ca_file))
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Call one bounded Grafana API route."""
        if not path.startswith("/api/") or path.startswith("//"):
            raise ValueError("ASC_GRAFANA_API_PATH_INVALID")
        connection = http.client.HTTPSConnection(
            self.host, self.port, context=self.context, timeout=15
        )
        payload = None if body is None else json.dumps(body).encode()
        try:
            connection.request(
                method,
                path,
                body=payload,
                headers={
                    "Authorization": self.authorization,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            response = connection.getresponse()
            response_body = response.read(4 * 1024 * 1024 + 1)
            if len(response_body) > 4 * 1024 * 1024:
                raise GrafanaError("ASC_GRAFANA_RESPONSE_TOO_LARGE")
            if not 200 <= response.status < 300:
                raise GrafanaError(f"ASC_GRAFANA_HTTP_{response.status}")
            return json.loads(response_body) if response_body else {}
        finally:
            connection.close()

    def publish(
        self,
        folder_uid: str,
        dashboard: dict[str, Any],
        *,
        installation_id: str | None = None,
    ) -> None:
        """Create or update the exact owner dashboard in its existing folder."""
        folder_uid = grafana_identifier(folder_uid)
        uid = grafana_identifier(str(dashboard.get("uid", "")))
        if (folder_uid, uid) != grafana_scope(installation_id):
            raise GrafanaError("ASC_GRAFANA_EXACT_OWNER_SCOPE_REQUIRED")
        self.call("GET", f"/api/folders/{folder_uid}")
        prepared = dict(dashboard)
        prepared["id"] = None
        prepared["version"] = 0
        try:
            current = self.call("GET", f"/api/dashboards/uid/{uid}")
        except GrafanaError as error:
            if str(error) != "ASC_GRAFANA_HTTP_404":
                raise
        else:
            if current["meta"].get("folderUid") != folder_uid:
                raise GrafanaError("ASC_GRAFANA_DASHBOARD_UID_OWNED_BY_OTHER_FOLDER")
            prepared["id"] = current["dashboard"]["id"]
            prepared["version"] = current["dashboard"]["version"]
        result = self.call(
            "POST",
            "/api/dashboards/db",
            {
                "dashboard": prepared,
                "folderUid": folder_uid,
                "overwrite": False,
                "message": "advance-screening owned deployment",
            },
        )
        if result.get("status") != "success" or result.get("uid") != uid:
            raise GrafanaError("ASC_GRAFANA_PUBLICATION_NOT_CONFIRMED")


def main() -> None:
    """Publish the configured dashboard once."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    dashboard_path = Path(required("AELEV_ASC_GRAFANA_DASHBOARD_FILE"))
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    client = GrafanaClient(
        required("AELEV_ASC_GRAFANA_URL"),
        Path(required("AELEV_ASC_GRAFANA_CA_FILE")),
        _private_secret(Path(required("AELEV_ASC_GRAFANA_TOKEN_FILE"))),
    )
    client.publish(
        required("AELEV_ASC_GRAFANA_FOLDER_UID"),
        dashboard,
        installation_id=(
            None
            if os.environ.get("AELEV_ASC_GRAFANA_INSTALLATION_ID", "legacy")
            in {"", "legacy"}
            else os.environ["AELEV_ASC_GRAFANA_INSTALLATION_ID"]
        ),
    )
    LOGGER.info(
        json.dumps(
            {"uid": dashboard["uid"], "status": "published"},
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
