"""Read the existing owner-declared certificate lifecycle receipt (ADR-0166)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from cryptography import x509


def object_value(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("certificate lifecycle object invalid")
    return cast(dict[str, Any], value)


def validate(
    raw: bytes,
    *,
    owner: str,
    own_certificate: Path,
    read: Callable[[Path, int], bytes],
) -> None:
    settings = object_value(json.loads(raw))
    bindings = object_value(settings.get("certificates"))
    if (
        set(settings) != {"consumer_owner", "report", "certificates"}
        or settings["consumer_owner"] != owner
        or not isinstance(settings["report"], str)
        or not Path(settings["report"]).is_absolute()
        or not 1 <= len(bindings) <= 32
        or str(own_certificate) not in bindings.values()
    ):
        raise ValueError("certificate lifecycle settings invalid")
    for identifier, filename in bindings.items():
        if (
            re.fullmatch(r"[a-z][a-z0-9-]{0,63}", identifier) is None
            or not isinstance(filename, str)
            or not Path(filename).is_absolute()
        ):
            raise ValueError("certificate lifecycle binding invalid")
    report = object_value(json.loads(read(Path(settings["report"]), 65536)))
    if (
        type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("owner") != "telemetry-certificate-renewal"
        or report.get("consumer_owner") != owner
        or report.get("renewal_healthy") is not True
        or report.get("ready") is not True
    ):
        raise ValueError("certificate lifecycle report unavailable")
    now = time.time()
    for name in ("checked_at", "last_success_at"):
        value = report.get(name)
        if (
            not isinstance(value, int | float)
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0 <= value <= now
            or (name == "checked_at" and now - value > 180)
        ):
            raise ValueError("certificate lifecycle report stale")
    rows = report.get("certificates")
    if not isinstance(rows, list) or len(cast(list[object], rows)) != len(bindings):
        raise ValueError("certificate lifecycle inventory mismatch")
    seen: set[str] = set()
    for item in cast(list[object], rows):
        row = object_value(item)
        if (
            row.get("healthy") is not True
            or not isinstance(row.get("id"), str)
            or row["id"] not in bindings
            or row["id"] in seen
        ):
            raise ValueError("certificate lifecycle identity mismatch")
        for name in ("certificate_expires_at", "ca_expires_at"):
            value = row.get(name)
            if (
                not isinstance(value, int | float)
                or isinstance(value, bool)
                or not math.isfinite(value)
                or value - now <= 30 * 86400
            ):
                raise ValueError("certificate lifecycle runway insufficient")
        filename = Path(bindings[row["id"]])
        material = read(filename, 65536)
        certificate = x509.load_pem_x509_certificate(material)
        if (
            hashlib.sha256(material).hexdigest() != row.get("certificate_sha256")
            or certificate.not_valid_after_utc.timestamp()
            != row["certificate_expires_at"]
            or material != read(filename, 65536)
        ):
            raise ValueError("certificate lifecycle leaf mismatch")
        seen.add(row["id"])
    if seen != set(bindings):
        raise ValueError("certificate lifecycle inventory mismatch")
