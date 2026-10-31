"""Receive only public approved renewal outputs in this owner's exact volumes."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast

from .events import object_value
from .installation_egress_delivery import bundle
from .installation_journal import reason
from .installation_material import FILES, existing, root_directory, seed
from .installation_tls_staging import PAIRS, refresh

ROOT = Path("/var/lib/aelev-renewal")
PROFILES = {
    "publisher-certificate-renewal": ("publisher-renewal-status", {"status"}),
    "postgresql-client-renewal": ("sql-renewal-status", {"database"}),
    "telemetry-certificate-renewal": (
        "telemetry-renewal-status",
        {"telemetry-client", "telemetry-sender"},
    ),
}


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def require(value: bool) -> None:
    if not value:
        raise ValueError("ASC_INSTALL_CERTIFICATE_DELIVERY_SCOPE_INVALID")


def run(value: dict[str, Any], root: Path = ROOT) -> dict[str, Any]:
    """Keep private keys/trust unchanged; the canonical seeder owns publication."""
    require(
        set(value)
        == {
            "owner",
            "schema_version",
            "consumer_owner",
            "installation_id",
            "destinations",
            "report_destination",
            "report",
            "certificates",
        }
    )
    owner = value["owner"]
    require(
        owner in PROFILES
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["consumer_owner"] == "advance-screening"
    )
    installation = value["installation_id"]
    require(
        str(uuid.UUID(installation)) == installation
        and uuid.UUID(installation).int != 0
    )
    status_role, roles = PROFILES[owner]
    target = object_value(value["report_destination"])
    require(
        set(target) == {"volume", "role", "file"}
        and target["role"] == status_role
        and target["file"] == "status.json"
    )
    report = object_value(value["report"])
    now = time.time()
    require(
        report.get("owner") == owner
        and type(report.get("schema_version")) is int
        and report["schema_version"] == 1
        and type(report.get("healthy")) is bool
        and type(report.get("checked_at")) in (float, int)
        and 0 <= now - report["checked_at"] <= 120
    )
    if owner in {"telemetry-certificate-renewal", "publisher-certificate-renewal"}:
        require(report.get("consumer_owner") == "advance-screening")
    destinations = value["destinations"]
    certificates = value["certificates"]
    require(isinstance(destinations, list) and isinstance(certificates, list))
    destinations = cast(list[Any], destinations)
    certificates = [object_value(item) for item in cast(list[Any], certificates)]
    require(1 <= len(destinations) <= 16)
    ids: dict[str, dict[str, Any]] = {}
    for item in destinations:
        item = object_value(item)
        require(
            set(item) == {"id", "volume", "role", "file"}
            and item["role"] in roles
            and item["file"] in PAIRS[item["role"]]
            and isinstance(item["id"], str)
            and item["id"] not in ids
        )
        ids[item["id"]] = item
    require(len({(item["role"], item["file"]) for item in ids.values()}) == len(ids))
    require(
        {(item["role"], item["file"]) for item in ids.values()}
        == {(role, name) for role in roles for name in PAIRS[role]}
    )
    require(report["healthy"] or not certificates)
    require(
        not report["healthy"] or {item.get("id") for item in certificates} == set(ids)
    )
    status = root / status_role
    root_directory(status)
    descriptor = os.open(status, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report_filename = target["file"]
        previous_report = status / report_filename
        if previous_report.exists() or previous_report.is_symlink():
            previous = object_value(json.loads(existing(previous_report, 0o644)))
            require(report["checked_at"] >= previous.get("checked_at", 0))
            require(
                report["checked_at"] != previous.get("checked_at") or report == previous
            )
        prepared: dict[str, tuple[dict[str, bytes], dict[str, str]]] = {}
        hashes: dict[str, str] = {}
        reports = (
            {"client": report}
            if owner == "postgresql-client-renewal"
            else {item["id"]: item for item in report["certificates"]}
        )
        for item in certificates:
            item = object_value(item)
            require(
                set(item) == {"id", "certificate_base64", "issuer_certificate_base64"}
            )
            name = item["id"]
            require(name in ids and name not in hashes)
            destination = ids[name]
            role, filename = destination["role"], destination["file"]
            if role not in prepared:
                path = root / role
                root_directory(path)
                content = {
                    f: existing(path / f, 0o600)
                    for f in FILES[role]
                    if (path / f).exists()
                }
                prepared[role] = (content, {})
            content, issuers = prepared[role]
            raw = base64.b64decode(item["certificate_base64"], validate=True)
            require(0 < len(raw) <= 65536)
            digest = hashlib.sha256(raw).hexdigest()
            entry = reports["client" if owner == "postgresql-client-renewal" else name]
            require(entry["certificate_sha256"] == digest and entry["healthy"] is True)
            content[filename] = raw
            issuers[filename] = item["issuer_certificate_base64"]
            hashes[name] = digest
        # Every leaf retains its own identity/profile. The public success report
        # is committed last; exact replay completes any interrupted seed.
        for role, (content, issuers) in prepared.items():
            refresh(
                root / role,
                bundle(installation, role, content),
                installation,
                issuers=issuers,
            )
        seed(
            status,
            bundle(installation, status_role, {report_filename: encoded(report)}),
            replace=True,
            refresh_status=True,
        )
        seed(
            status,
            bundle(installation, status_role, {report_filename: encoded(report)}),
            verify_only=True,
        )
        return {
            "code": "CERTIFICATE_DELIVERY_VERIFIED",
            "installation_id": installation,
            "report_sha256": hashlib.sha256(encoded(report)).hexdigest(),
            "certificate_sha256": hashes,
        }
    finally:
        os.close(descriptor)


def main() -> None:
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        require(len(raw) <= 1024 * 1024)
        result = run(object_value(json.loads(raw)))
        sys.stdout.buffer.write(encoded(result) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        sys.stderr.write(json.dumps({"code": reason(error)}) + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
