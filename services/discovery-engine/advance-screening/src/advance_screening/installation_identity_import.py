"""Validate this owner's private copy of the public SPIRE bootstrap export."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from typing import Any

from .events import object_value

NAMES = {"plan.json", "bundle.crt", "join-token", "receipt.json"}


def decode(value: Any, request: dict[str, Any]) -> dict[str, bytes]:
    """Bind a privately supplied package to the canonical own registration.

    Expiry is enforced by the provider before initial attestation. An already
    attested agent repeats using its retained node state, not the initial token.
    No token, certificate bytes or exception text may enter a public receipt.
    """
    try:
        members = object_value(value)
        if set(members) != NAMES:
            raise ValueError
        files: dict[str, bytes] = {}
        for name, encoded in members.items():
            if not isinstance(encoded, str) or len(encoded) > 87384:
                raise ValueError
            raw = base64.b64decode(encoded, validate=True)
            if not 0 < len(raw) <= 65536:
                raise ValueError
            files[name] = raw
        receipt = object_value(json.loads(files["receipt.json"]))
        expected = {
            "owner": "infrastructure-spire",
            "schema_version": 1,
            "kind": "agent-bootstrap-export",
            "resource_owner": "advance-screening",
            "operation_id": request["operation_id"],
            "node_id": request["node_id"],
            "request_digest": hashlib.sha256(
                json.dumps(request, sort_keys=True).encode()
            ).hexdigest(),
            "files": {
                name: hashlib.sha256(raw).hexdigest()
                for name, raw in files.items()
                if name != "receipt.json"
            },
        }
        expires = receipt.get("expires_at")
        if (
            set(receipt) != {*expected, "expires_at"}
            or any(receipt.get(k) != v for k, v in expected.items())
            or type(receipt["schema_version"]) is not int
            or not isinstance(expires, float | int)
            or isinstance(expires, bool)
            or not math.isfinite(expires)
            or expires <= 0
        ):
            raise ValueError
        plan = {
            key: request[key]
            for key in (
                "owner",
                "schema_version",
                "environment",
                "trust_domain",
                "spiffe_id",
                "node_id",
                "server_address",
                "svid_ttl_seconds",
            )
            if key in request
        } | {"server_port": request.get("server_port", 8081)}
        if object_value(json.loads(files["plan.json"])) != plan:
            raise ValueError
        return files
    except (ValueError, TypeError, KeyError):
        raise ValueError("ASC_INSTALL_SPIRE_BOOTSTRAP_PACKAGE_INVALID") from None
