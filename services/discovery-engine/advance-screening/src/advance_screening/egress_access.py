"""Read only the public operator renewal report, never PKI/admin credentials."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, cast

from .environment import getenv

MAX_AGE = 180
TIMES = (
    "checked_at",
    "last_success_at",
    "last_renewed_at",
    "last_failure_at",
    "certificate_expires_at",
    "grant_expires_at",
    "ca_expires_at",
    "server_certificate_expires_at",
)


def decode_status(
    content: bytes, *, now: float | None = None, server_only: bool = False
) -> dict[str, Any]:
    """Project only bounded public report fields, never operator paths or payloads."""
    now = time.time() if now is None else now
    try:
        if len(content) > 8192:
            raise ValueError("report too large")
        loaded = json.loads(content)
        if not isinstance(loaded, dict):
            raise ValueError("invalid report")
        report = cast(dict[str, Any], loaded)
        if report.get("schema_version") != 1:
            raise ValueError("invalid report")
        result: dict[str, Any] = {"healthy": report.get("healthy") is True}
        for key in TIMES:
            value = report.get(key)
            if value is not None and (
                type(value) not in {int, float} or not math.isfinite(value) or value < 0
            ):
                raise ValueError("invalid timestamp")
            result[key] = value
        for key in ("code", "last_failure_code", "stage", "last_failure_stage"):
            value = report.get(key)
            if value is not None and (
                not isinstance(value, str)
                or len(value) > 80
                or not value.replace("_", "").isalnum()
                or value.upper() != value
            ):
                raise ValueError("invalid code")
            result[key] = value
        error_type = report.get("last_failure_type")
        if error_type is not None and (
            not isinstance(error_type, str)
            or len(error_type) > 80
            or not error_type.isascii()
            or not error_type.isalnum()
        ):
            raise ValueError("invalid error type")
        result["last_failure_type"] = error_type
        checked = result["checked_at"]
        if checked is None or not 0 <= now - checked <= MAX_AGE:
            result.update(healthy=False, code="RENEWAL_STATUS_STALE")
        elif any(
            result[key] is None or result[key] <= now
            for key in (
                ("certificate_expires_at", "ca_expires_at")
                if server_only
                else ("certificate_expires_at", "grant_expires_at", "ca_expires_at")
            )
        ):
            result.update(
                healthy=False,
                code=result["code"] if not result["healthy"] else "ACCESS_EXPIRED",
            )
        if (
            result["server_certificate_expires_at"] is not None
            and result["server_certificate_expires_at"] <= now
        ):
            result.update(healthy=False, code="SERVER_CERTIFICATE_EXPIRED")
        result["ca_replacement_required"] = bool(
            result["ca_expires_at"] and result["ca_expires_at"] - now <= 10 * 86400
        )
        return result
    except (OSError, ValueError, TypeError, OverflowError):
        return {
            "healthy": False,
            "code": "RENEWAL_STATUS_UNAVAILABLE",
            "ca_replacement_required": False,
        }


def access_status(
    path: Path | None = None, *, now: float | None = None, server_only: bool = False
) -> dict[str, Any]:
    """A stale/missing report is unknown, never proof of network admission."""
    source = path or Path(
        getenv("AELEV_ASC_EGRESS_STATUS_FILE", "/run/egress-status/status.json")
    )
    try:
        with source.open("rb") as stream:
            content = stream.read(8193)
    except OSError:
        content = b""
    return decode_status(content, now=now, server_only=server_only)


def combined_status() -> dict[str, Any]:
    """Read two independent operator tasks through public delivery artifacts."""
    source = Path(
        getenv("AELEV_ASC_EGRESS_STATUS_FILE", "/run/egress-status/status.json")
    )
    client = access_status(source)
    server_source = Path(
        getenv(
            "AELEV_ASC_EGRESS_SERVER_STATUS_FILE",
            str(source.with_name("server-status.json")),
        )
    )
    server = access_status(server_source, server_only=True)
    client["server"] = server
    client["server_certificate_expires_at"] = server.get("certificate_expires_at")
    if not server["healthy"]:
        if client["healthy"]:
            client["code"] = "SERVER_RENEWAL_UNHEALTHY"
        client["healthy"] = False
    return client


def access_metrics() -> str:
    status = combined_status()
    lines = [
        "# TYPE aelev_asc_egress_renewal_healthy gauge",
        f"aelev_asc_egress_renewal_healthy {int(status['healthy'])}",
        "# TYPE aelev_asc_egress_ca_replacement_required gauge",
        "aelev_asc_egress_ca_replacement_required "
        f"{int(status['ca_replacement_required'])}",
    ]
    for field in TIMES:
        if status.get(field) is not None:
            name = "aelev_asc_egress_" + field
            lines.extend((f"# TYPE {name} gauge", f"{name} {status[field]}"))
    return "\n".join(lines) + "\n"
