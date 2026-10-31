"""Observe an operator's public SQL renewal result, never its authority/key."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from cryptography import x509

from .environment import database_url, getenv

MAX_AGE = 180
TIMES = (
    "checked_at",
    "last_success_at",
    "last_renewed_at",
    "last_verified_connection_at",
    "last_failure_at",
    "certificate_expires_at",
    "ca_expires_at",
)


def decode(
    content: bytes,
    *,
    leaf_sha256: str,
    expires_at: float,
    ca_expires_at: float,
    now: float,
) -> dict[str, Any]:
    """Bind a fresh, bounded report to this service's actual delivered leaf."""
    try:
        if len(content) > 8192:
            raise ValueError

        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            value: dict[str, Any] = {}
            for key, item in items:
                if key in value:
                    raise ValueError
                value[key] = item
            return value

        decoded: Any = json.loads(content, object_pairs_hook=pairs)
        if not isinstance(decoded, dict):
            raise ValueError
        report = cast(dict[str, Any], decoded)
        if (
            report.get("owner") != "postgresql-client-renewal"
            or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1
            or type(report.get("healthy")) is not bool
        ):
            raise ValueError
        if not isinstance(report.get("code"), str):
            raise ValueError
        result: dict[str, Any] = {"healthy": report["healthy"]}
        for key in ("code", "last_failure_code"):
            value = report.get(key)
            if value is not None and (
                not isinstance(value, str)
                or re.fullmatch(r"PG_RENEWAL_[A-Z_]{1,90}", value) is None
            ):
                raise ValueError
            result[key] = value
        for key in TIMES:
            value = report.get(key)
            if value is not None and (
                type(value) not in (int, float) or not math.isfinite(value) or value < 0
            ):
                raise ValueError
            result[key] = value
        if (
            report.get("certificate_sha256") != leaf_sha256
            or result["certificate_expires_at"] != expires_at
            or result["ca_expires_at"] != ca_expires_at
        ):
            result.update(healthy=False, code="PG_RENEWAL_REPORT_MATERIAL_MISMATCH")
        elif (
            result["checked_at"] is None
            or not 0 <= now - result["checked_at"] <= MAX_AGE
        ):
            result.update(healthy=False, code="PG_RENEWAL_STATUS_STALE")
        elif min(expires_at, ca_expires_at) <= now:
            result.update(healthy=False, code="PG_RENEWAL_CERTIFICATE_EXPIRED")
        return result
    except (ValueError, TypeError, KeyError):
        return {"healthy": False, "code": "PG_RENEWAL_REPORT_INVALID"}


def status() -> dict[str, Any]:
    """Read only the configured own report and public SQL certificate material."""
    path = getenv("AELEV_ASC_SQL_RENEWAL_STATUS_FILE", "").strip()
    if not path:
        return {"healthy": False, "code": "PG_RENEWAL_NOT_CONFIGURED"}
    try:
        query = parse_qs(urlsplit(database_url()).query)
        leaf_path, ca_path = (Path(query[key][0]) for key in ("sslcert", "sslrootcert"))
        if any(
            p.is_symlink() or p.stat().st_size > 65536 for p in (leaf_path, ca_path)
        ):
            raise ValueError
        leaf, ca = leaf_path.read_bytes(), ca_path.read_bytes()
        expires = x509.load_pem_x509_certificate(leaf).not_valid_after_utc.timestamp()
        ca_expires = x509.load_pem_x509_certificate(ca).not_valid_after_utc.timestamp()
        report_path = Path(path)
        if report_path.is_symlink() or report_path.stat().st_size > 8192:
            raise ValueError
        return decode(
            report_path.read_bytes(),
            leaf_sha256=hashlib.sha256(leaf).hexdigest(),
            expires_at=expires,
            ca_expires_at=ca_expires,
            now=time.time(),
        )
    except (OSError, ValueError, KeyError, IndexError):
        return {"healthy": False, "code": "PG_RENEWAL_STATUS_UNAVAILABLE"}


def metrics() -> str:
    """Expose renewal health separately from process liveness and SQL readiness."""
    value = status()
    lines = [
        "# TYPE aelev_asc_sql_certificate_renewal_healthy gauge",
        f"aelev_asc_sql_certificate_renewal_healthy {int(value['healthy'])}",
    ]
    for key in TIMES:
        sample = value.get(key)
        if isinstance(sample, int | float):
            name = "aelev_asc_sql_certificate_" + key.removeprefix("certificate_")
            lines.extend([f"# TYPE {name} gauge", f"{name} {float(sample)}"])
    lines.append(
        'aelev_asc_sql_certificate_renewal_status{code="' + str(value["code"]) + '"} 1'
    )
    return "\n".join(lines) + "\n"
