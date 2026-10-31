"""Observe the existing operator's public telemetry certificate report."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, cast

from .environment import getenv


def decode(content: bytes, runtime_sha256: str, now: float) -> dict[str, Any]:
    """Require fresh own material and expose only bounded public fields."""
    try:
        if len(content) > 32768:
            raise ValueError

        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in items:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        raw: Any = json.loads(content, object_pairs_hook=pairs)
        if not isinstance(raw, dict):
            raise ValueError
        report = cast(dict[str, Any], raw)
        if (
            report.get("owner") != "telemetry-certificate-renewal"
            or report.get("consumer_owner") != "advance-screening"
            or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1
            or type(report.get("healthy")) is not bool
        ):
            raise ValueError

        def number(value: Any) -> float:
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError
            return float(value)

        def code(value: Any) -> str:
            if (
                not isinstance(value, str)
                or re.fullmatch(r"TELEMETRY_RENEWAL_[A-Z_]{1,90}", value) is None
            ):
                raise ValueError
            return value

        checked = number(report.get("checked_at"))
        loaded = report.get("certificates")
        if not isinstance(loaded, list):
            raise ValueError
        entries = cast(list[Any], loaded)
        if not 1 <= len(entries) <= 32:
            raise ValueError
        certificates: list[dict[str, Any]] = []
        names: set[str] = set()
        runtime_matches = False
        for unknown in entries:
            if not isinstance(unknown, dict):
                raise ValueError
            entry = cast(dict[str, Any], unknown)
            name = entry.get("id")
            if (
                not isinstance(name, str)
                or re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name) is None
                or name in names
            ):
                raise ValueError
            names.add(name)
            if type(entry.get("healthy")) is not bool:
                raise ValueError
            value: dict[str, Any] = {
                "id": name,
                "healthy": entry["healthy"],
                "code": code(entry.get("code")),
            }
            for field in (
                "certificate_expires_at",
                "ca_expires_at",
                "last_renewed_at",
                "last_failure_at",
            ):
                value[field] = (
                    number(entry[field]) if entry.get(field) is not None else None
                )
            if (
                value["certificate_expires_at"] is None
                or value["ca_expires_at"] is None
            ):
                raise ValueError
            if min(value["certificate_expires_at"], value["ca_expires_at"]) <= now:
                value.update(
                    healthy=False, code="TELEMETRY_RENEWAL_CERTIFICATE_EXPIRED"
                )
            value["last_failure_code"] = (
                code(entry["last_failure_code"])
                if entry.get("last_failure_code") is not None
                else None
            )
            if name == "runtime":
                runtime_matches = entry.get("certificate_sha256") == runtime_sha256
            certificates.append(value)
        result = {
            "healthy": report["healthy"] and all(c["healthy"] for c in certificates),
            "code": code(report.get("code")),
            "checked_at": checked,
            "certificates": certificates,
        }
        if not runtime_matches:
            result.update(healthy=False, code="TELEMETRY_RENEWAL_MATERIAL_MISMATCH")
        elif not 0 <= now - checked <= 180:
            result.update(healthy=False, code="TELEMETRY_RENEWAL_STATUS_STALE")
        return result
    except (ValueError, TypeError, KeyError):
        return {
            "healthy": False,
            "code": "TELEMETRY_RENEWAL_REPORT_INVALID",
            "certificates": [],
        }


def status() -> dict[str, Any]:
    """No authority, CA private key, SQL access or network request is needed."""
    try:
        source = Path(getenv("AELEV_ASC_TELEMETRY_RENEWAL_STATUS_FILE", ""))
        certificate = Path(getenv("AELEV_ASC_TELEMETRY_CLIENT_CERT_FILE", ""))
        if (
            source.is_symlink()
            or certificate.is_symlink()
            or source.stat().st_size > 32768
            or certificate.stat().st_size > 65536
        ):
            raise ValueError
        return decode(
            source.read_bytes(),
            hashlib.sha256(certificate.read_bytes()).hexdigest(),
            time.time(),
        )
    except (OSError, ValueError):
        return {
            "healthy": False,
            "code": "TELEMETRY_RENEWAL_STATUS_UNAVAILABLE",
            "certificates": [],
        }


def metrics() -> str:
    """Project report health and per-identity expiry into the existing metrics."""
    value = status()
    lines = [
        "# TYPE aelev_asc_telemetry_certificate_renewal_healthy gauge",
        f"aelev_asc_telemetry_certificate_renewal_healthy {int(value['healthy'])}",
    ]
    for item in value["certificates"]:
        labels = '{identity="' + item["id"] + '"}'
        for field in ("certificate_expires_at", "ca_expires_at"):
            lines.append(
                "aelev_asc_telemetry_" + field + labels + " " + str(item[field])
            )
    lines.append(
        'aelev_asc_telemetry_certificate_renewal_status{code="' + value["code"] + '"} 1'
    )
    return "\n".join(lines) + "\n"
