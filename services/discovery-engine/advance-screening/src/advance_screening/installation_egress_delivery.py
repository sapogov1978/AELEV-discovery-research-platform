"""Deliver an already approved leaf and public reports, never renew a right."""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from .egress_access import decode_status
from .events import object_value
from .installation_journal import reason
from .installation_material import FILES, existing, root_directory, seed
from .json_codec import encode

EGRESS = Path("/var/lib/aelev-egress")
STATUS = Path("/var/lib/aelev-egress-status")


def bundle(installation: str, role: str, files: dict[str, bytes]) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "role": role,
        "files": {name: base64.b64encode(raw).decode() for name, raw in files.items()},
    }


def describe(installation: str, root: Path = EGRESS) -> dict[str, Any]:
    """Read only the existing owned bundle; never expose a key or approval."""
    root_directory(root)
    content = {
        name: existing(root / name, 0o600)
        for name in FILES["egress"]
        if (root / name).exists()
    }
    if not {"ca.crt", "client.crt", "client.key"} <= content.keys():
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_INCOMPLETE")
    seed(root, bundle(installation, "egress", content), verify_only=True)
    try:
        certificate = x509.load_pem_x509_certificate(content["client.crt"])
        identities = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.UniformResourceIdentifier)
        if len(identities) != 1 or not identities[0].startswith("spiffe://"):
            raise ValueError
    except (ValueError, x509.ExtensionNotFound):
        raise ValueError("ASC_INSTALL_EGRESS_BINDING_INVALID") from None
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "code": "ASC_INSTALL_EGRESS_BINDING_VERIFIED",
        "identity": identities[0],
        "ca_sha256": hashlib.sha256(content["ca.crt"]).hexdigest(),
    }


def public_report(value: Any, *, server: bool, now: float) -> dict[str, Any]:
    report = decode_status(encode(value), now=now, server_only=server)
    checked = report.get("checked_at")
    if (
        not isinstance(checked, int | float)
        or isinstance(checked, bool)
        or not 0 <= now - checked <= 120
        or report.get("code") in {"RENEWAL_STATUS_UNAVAILABLE", "RENEWAL_STATUS_STALE"}
    ):
        raise ValueError("ASC_INSTALL_EGRESS_REPORT_NOT_CURRENT")
    return {"schema_version": 1, **report}


def validate_leaf(
    raw: bytes, previous: bytes, key: bytes, ca: bytes, identity: str
) -> x509.Certificate:
    try:
        certificate = x509.load_pem_x509_certificate(raw)
        old = x509.load_pem_x509_certificate(previous)
        authorities = x509.load_pem_x509_certificates(ca)
        now = datetime.now(UTC)
        for value in (old, certificate):
            if value.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value.get_values_for_type(x509.UniformResourceIdentifier) != [identity]:
                raise ValueError
        if (
            certificate.extensions.get_extension_for_class(
                x509.BasicConstraints
            ).value.ca
            or ExtendedKeyUsageOID.CLIENT_AUTH
            not in certificate.extensions.get_extension_for_class(
                x509.ExtendedKeyUsage
            ).value
            or not certificate.not_valid_before_utc
            <= now
            < certificate.not_valid_after_utc
            or certificate.not_valid_after_utc < old.not_valid_after_utc
            or any(
                extension.critical
                and isinstance(extension.value, x509.UnrecognizedExtension)
                for extension in certificate.extensions
            )
        ):
            raise ValueError
        public = serialization.load_pem_private_key(key, password=None).public_key()
        if public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        ) != certificate.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        ):
            raise ValueError
        for issuer in authorities:
            try:
                certificate.verify_directly_issued_by(issuer)
                if (
                    not issuer.not_valid_before_utc <= now < issuer.not_valid_after_utc
                    or not issuer.extensions.get_extension_for_class(
                        x509.BasicConstraints
                    ).value.ca
                ):
                    raise ValueError
                break
            except (ValueError, TypeError, InvalidSignature):
                continue
        else:
            raise ValueError
        return certificate
    except (ValueError, TypeError, x509.ExtensionNotFound, UnsupportedAlgorithm):
        raise ValueError("ASC_INSTALL_EGRESS_CERTIFICATE_REJECTED") from None


def run(
    value: dict[str, Any], egress: Path = EGRESS, status: Path = STATUS
) -> dict[str, Any]:
    fields = {
        "owner",
        "schema_version",
        "installation_id",
        "identity",
        "ca_sha256",
        "certificate_base64",
        "client_status",
        "server_status",
    }
    if (
        set(value) != fields
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or not isinstance(value.get("identity"), str)
        or not value["identity"].startswith("spiffe://")
        or re.fullmatch(r"[a-f0-9]{64}", value.get("ca_sha256", "")) is None
        or str(uuid.UUID(value["installation_id"])) != value["installation_id"]
    ):
        raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID")
    installation = value["installation_id"]
    for root in (egress, status):
        root_directory(root)
    descriptor = os.open(status, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_BUSY") from None
        manifest = object_value(
            json.loads(existing(egress / ".asc-material.json", 0o600))
        )
        if (
            manifest.get("owner") != "advance-screening"
            or manifest.get("role") != "egress"
            or manifest.get("installation_id") != installation
        ):
            raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID")
        status_marker = status / ".asc-material.json"
        if any(
            p.name not in {*FILES["egress-status"], status_marker.name}
            for p in status.iterdir()
        ):
            raise ValueError("ASC_INSTALL_EGRESS_STATUS_SCOPE_INVALID")
        if status_marker.exists() or status_marker.is_symlink():
            binding = object_value(json.loads(existing(status_marker, 0o600)))
            if (
                binding.get("owner") != "advance-screening"
                or binding.get("role") != "egress-status"
                or binding.get("installation_id") != installation
            ):
                raise ValueError("ASC_INSTALL_EGRESS_STATUS_SCOPE_INVALID")
        elif any(status.iterdir()):
            raise ValueError("ASC_INSTALL_EGRESS_STATUS_SCOPE_INVALID")
        content = {
            name: existing(egress / name, 0o600)
            for name in FILES["egress"]
            if (egress / name).exists()
        }
        if (
            not {"ca.crt", "client.crt", "client.key"} <= content.keys()
            or hashlib.sha256(content["ca.crt"]).hexdigest() != value["ca_sha256"]
        ):
            raise ValueError("ASC_INSTALL_EGRESS_TRUST_CHANGED")
        now = time.time()
        client = public_report(value["client_status"], server=False, now=now)
        reports = {"status.json": client}
        if value["server_status"] is not None:
            reports["server-status.json"] = public_report(
                value["server_status"], server=True, now=now
            )
        for name, report in reports.items():
            path = status / name
            if path.exists() or path.is_symlink():
                previous = object_value(json.loads(existing(path, 0o644)))
                if report["checked_at"] < previous.get("checked_at", 0) or (
                    report["checked_at"] == previous.get("checked_at")
                    and report != previous
                ):
                    raise ValueError("ASC_INSTALL_EGRESS_REPORT_REPLAYED")
        if client["healthy"]:
            raw = base64.b64decode(value["certificate_base64"], validate=True)
            if not 0 < len(raw) <= 65536:
                raise ValueError("ASC_INSTALL_EGRESS_CERTIFICATE_REJECTED")
            cert = validate_leaf(
                raw,
                content["client.crt"],
                content["client.key"],
                content["ca.crt"],
                value["identity"],
            )
            if (
                abs(
                    cert.not_valid_after_utc.timestamp()
                    - client["certificate_expires_at"]
                )
                > 1
            ):
                raise ValueError("ASC_INSTALL_EGRESS_REPORT_CERTIFICATE_MISMATCH")
            content["client.crt"] = raw
            seed(egress, bundle(installation, "egress", content), replace=True)
            seed(egress, bundle(installation, "egress", content), verify_only=True)
        elif value["certificate_base64"] is not None:
            raise ValueError("ASC_INSTALL_EGRESS_FAILURE_CANNOT_ROTATE")
        seed(
            status,
            bundle(
                installation,
                "egress-status",
                {name: encode(report) for name, report in reports.items()},
            ),
            replace=True,
        )
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation,
            "code": "ASC_INSTALL_EGRESS_DELIVERY_VERIFIED",
            "healthy": client["healthy"],
            "certificate_sha256": hashlib.sha256(content["client.crt"]).hexdigest(),
            "checked_at": client["checked_at"],
            "rights_changed": False,
            "queue_resumed": False,
        }
    finally:
        os.close(descriptor)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--describe", action="store_true")
    parser.add_argument("--installation-id")
    args = parser.parse_args()
    try:
        if args.describe:
            if args.installation_id is None:
                raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID")
            result = describe(args.installation_id)
            sys.stdout.buffer.write(encode(result) + b"\n")
            return
        if args.installation_id is not None:
            raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID")
        raw = sys.stdin.buffer.read(131073)
        if len(raw) > 131072:
            raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_TOO_LARGE")
        result = run(object_value(json.loads(raw)))
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
