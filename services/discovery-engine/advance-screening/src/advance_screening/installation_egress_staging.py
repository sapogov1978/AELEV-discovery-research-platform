"""Refresh only an unchanged identity's renewed, owned staging credentials."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import stat
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from cryptography import x509

from .events import object_value
from .installation_egress_delivery import validate_leaf
from .installation_journal import reason
from .installation_material import FILES, LIMIT, existing, root_directory, seed
from .json_codec import encode

ROOT = Path("/var/lib/aelev-material")
CODE = "ASC_INSTALL_EGRESS_STAGING_VERIFIED"


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ASC_INSTALL_EGRESS_STAGING_GRANT_CHANGED")
        result[key] = value
    return result


def invalid_constant(_value: str) -> NoReturn:
    raise ValueError("ASC_INSTALL_EGRESS_STAGING_GRANT_CHANGED")


def grant_renewal(previous: bytes, current: bytes) -> None:
    """Compare the owner's cached artifact, never issue or interpret a grant."""
    old = object_value(
        json.loads(
            previous, object_pairs_hook=unique_object, parse_constant=invalid_constant
        )
    )
    new = object_value(
        json.loads(
            current, object_pairs_hook=unique_object, parse_constant=invalid_constant
        )
    )
    if encode({k: v for k, v in old.items() if k != "expires_at"}) != encode(
        {k: v for k, v in new.items() if k != "expires_at"}
    ):
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_GRANT_CHANGED")
    try:
        before, after = (
            datetime.fromisoformat(value["expires_at"]) for value in (old, new)
        )
        if (
            before.tzinfo is None
            or after.tzinfo is None
            or after < before
            or after <= datetime.now(UTC)
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_GRANT_CHANGED") from None


def refresh(root: Path, document: dict[str, Any], installation: str) -> dict[str, Any]:
    """The caller holds the installation lease; shared seed owns atomic recovery."""
    if (
        document.get("owner") != "advance-screening"
        or document.get("schema_version") != 1
        or type(document.get("schema_version")) is not int
        or document.get("installation_id") != installation
        or document.get("role") != "egress"
    ):
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_SCOPE_INVALID")
    # Validate the whole untrusted bundle with the one canonical material
    # writer. This private directory is inside the helper's ephemeral tmpfs.
    with tempfile.TemporaryDirectory(prefix="asc-egress-source-") as name:
        source = Path(name).resolve()
        seed(source, document)
        content = {
            key: existing(source / key, 0o600)
            for key in FILES["egress"]
            if (source / key).exists()
        }
    required = {"ca.crt", "client.crt", "client.key"}
    if not required <= content.keys():
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_SCOPE_INVALID")
    root_directory(root)
    if root.stat().st_uid != os.getuid() or stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_ROOT_UNSAFE")
    if not any(root.iterdir()):
        # No admitted trust exists yet. The parent's ordinary non-replacing
        # seed remains responsible for first initialization.
        return {"ready": True, "code": CODE}
    marker = object_value(json.loads(existing(root / ".asc-material.json", 0o600)))
    wanted = {key: hashlib.sha256(raw).hexdigest() for key, raw in content.items()}
    managed = object_value(marker.get("files"))
    if not managed and marker.get("pending") == wanted:
        # An interrupted first seed must resume through the original writer,
        # not be treated as an already admitted credential rotation.
        seed(root, document)
        return {"ready": True, "code": CODE}
    previous = {
        key: existing(root / key, 0o600)
        for key in FILES["egress"]
        if (root / key).exists()
    }
    if previous == content and not marker.get("pending"):
        seed(root, document, verify_only=True)
        return {"ready": True, "code": CODE}
    if (
        previous.keys() != content.keys()
        or not required <= previous.keys()
        or any(
            previous[key] != content[key]
            or managed.get(key) != hashlib.sha256(content[key]).hexdigest()
            for key in ("ca.crt", "client.key")
        )
    ):
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_TRUST_CHANGED")
    try:
        certificate = x509.load_pem_x509_certificate(previous["client.crt"])
        identities = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.UniformResourceIdentifier)
        if len(identities) != 1 or not identities[0].startswith("spiffe://"):
            raise ValueError
    except (ValueError, x509.ExtensionNotFound):
        raise ValueError("ASC_INSTALL_EGRESS_STAGING_TRUST_CHANGED") from None
    validate_leaf(
        content["client.crt"],
        previous["client.crt"],
        previous["client.key"],
        previous["ca.crt"],
        identities[0],
    )
    if "grant.json" in content:
        grant_renewal(previous["grant.json"], content["grant.json"])
    # The shared writer revalidates scope, permissions, old manifest, unknown
    # files and exact pending input before any durable replacement. No new CA,
    # key, identity or scope can reach this narrowly checked call.
    seed(root, document, replace=True)
    seed(root, document, verify_only=True)
    return {"ready": True, "code": CODE}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation-id", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("ASC_INSTALL_MATERIAL_SIZE_INVALID")
        result = refresh(ROOT, object_value(json.loads(raw)), args.installation_id)
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
