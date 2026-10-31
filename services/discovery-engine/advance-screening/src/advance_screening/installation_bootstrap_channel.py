"""One exact, temporary installer permission; not a CA or runtime service."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import ssl
import stat
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .compute_transport import origin
from .events import object_value
from .installation_client import reserve_root
from .installation_files import atomic
from .installation_handover import preserve
from .installation_identity_import import decode
from .installation_material import existing
from .json_codec import encode
from .model_runtime import ModelUnavailable

LIMIT = 360000
PATH = "/v1/spire-bootstrap"
Provider = Callable[[bool], dict[str, Any]]


def endpoint(value: dict[str, Any]) -> tuple[str, int]:
    try:
        return origin(value)
    except ModelUnavailable:
        raise ValueError("ASC_INSTALL_BOOTSTRAP_ORIGIN_INVALID") from None


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def claim(invitation: dict[str, Any]) -> dict[str, Any]:
    return {
        key: invitation[key]
        for key in ("operation_id", "node_id", "request_sha256", "claim_id")
    }


class Exchange:
    """Durable claim precedes issuance; every retry rechecks the provider."""

    def __init__(self, root: Path, installation: str, request: dict[str, Any]) -> None:
        self.root = reserve_root(root, "installer-control", installation)
        self.installation = installation
        self.request = request

    @contextmanager
    def locked(self) -> Generator[None]:
        descriptor = os.open(
            self.root / "channel.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_LOCK_INVALID")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def initialize(self, url: str, trust: str, lifetime: int = 3600) -> Path:
        """Owner-provided HTTPS trust only; never generate an issuer here."""
        endpoint(
            {
                "owner": "advance-screening",
                "installation_id": self.installation,
                "url": url,
            }
        )
        if (
            type(lifetime) is not int
            or not 60 <= lifetime <= 86400
            or not 0 < len(trust) <= 65536
        ):
            raise ValueError("ASC_INSTALL_BOOTSTRAP_CONFIGURATION_INVALID")
        try:
            ssl.create_default_context(cadata=trust)
        except (ValueError, ssl.SSLError):
            raise ValueError("ASC_INSTALL_BOOTSTRAP_TRUST_INVALID") from None
        binding = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": self.installation,
            "url": url,
            "ca_certificate": trust,
            "request": self.request,
            "lifetime": lifetime,
        }
        with self.locked():
            previous = (self.root / "configuration.json").exists()
            preserve(self.root / "configuration.json", binding)
            path = self.root / "invitation.json"
            state = self.root / "state.json"
            if previous and (not state.exists() or not path.exists()):
                # Missing canonical state is not permission to mint another code.
                raise ValueError("ASC_INSTALL_BOOTSTRAP_STATE_LOST")
            if path.exists() or path.is_symlink():
                invitation = object_value(json.loads(existing(path, 0o600)))
                if invitation.get("configuration_sha256") != digest(binding):
                    raise ValueError("ASC_INSTALL_BOOTSTRAP_CONFIGURATION_CHANGED")
            else:
                invitation = {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "installation_id": self.installation,
                    "url": url,
                    "ca_certificate": trust,
                    "code": secrets.token_urlsafe(48),
                    "operation_id": self.request["operation_id"],
                    "node_id": self.request["node_id"],
                    "request_sha256": digest(self.request),
                    "configuration_sha256": digest(binding),
                    "claim_id": str(uuid.uuid4()),
                    "expires_at": time.time() + lifetime,
                }
                # Resume this same invitation if interrupted before state creation.
                atomic(path, encode(invitation))
            if not state.exists() and not state.is_symlink():
                atomic(
                    state,
                    encode(
                        {
                            "invitation_sha256": digest(invitation),
                            "phase": "READY",
                            "revoked": False,
                            "package_sha256": None,
                            "native_expires_at": None,
                        }
                    ),
                )
            self.state(invitation)
        return path

    def state(self, invitation: dict[str, Any]) -> dict[str, Any]:
        state = object_value(json.loads(existing(self.root / "state.json", 0o600)))
        if (
            set(state)
            != {
                "invitation_sha256",
                "phase",
                "revoked",
                "package_sha256",
                "native_expires_at",
            }
            or state["invitation_sha256"] != digest(invitation)
            or state["phase"] not in {"READY", "INTENT", "COMPLETE"}
            or type(state["revoked"]) is not bool
        ):
            raise ValueError("ASC_INSTALL_BOOTSTRAP_STATE_INVALID")
        return state

    def invitation(self) -> dict[str, Any]:
        value = object_value(json.loads(existing(self.root / "invitation.json", 0o600)))
        binding = object_value(
            json.loads(existing(self.root / "configuration.json", 0o600))
        )
        if (
            binding.get("request") != self.request
            or binding.get("installation_id") != self.installation
            or value.get("configuration_sha256") != digest(binding)
        ):
            raise ValueError("ASC_INSTALL_BOOTSTRAP_CONFIGURATION_CHANGED")
        return value

    def revoke(self) -> None:
        """Close this delivery permission; never recreate a SPIRE registration."""
        with self.locked():
            state = self.state(self.invitation())
            atomic(self.root / "state.json", encode({**state, "revoked": True}))

    def receive(
        self, code: str, value: dict[str, Any], provider: Provider
    ) -> dict[str, Any]:
        with self.locked():
            invitation = self.invitation()
            state = self.state(invitation)
            if (
                re.fullmatch(r"[A-Za-z0-9_-]{64}", code) is None
                or not hmac.compare_digest(code, invitation["code"])
                or value != claim(invitation)
                or state["revoked"]
                or time.time() >= invitation["expires_at"]
            ):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_CLAIM_REJECTED")
            initial = state["phase"] != "COMPLETE"
            if state["phase"] == "READY":
                state = {**state, "phase": "INTENT"}
                atomic(self.root / "state.json", encode(state))
            # The provider owns ambiguous token intents, expiry and revocation.
            # A COMPLETE delivery only exports: it never calls authorize again.
            package = provider(initial)
            files = decode(package, self.request)
            expires = object_value(json.loads(files["receipt.json"]))["expires_at"]
            if time.time() >= expires or time.time() >= invitation["expires_at"]:
                raise ValueError("ASC_INSTALL_BOOTSTRAP_NATIVE_EXPIRED")
            if not initial and (
                state["package_sha256"] != digest(package)
                or state["native_expires_at"] != expires
            ):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_RESULT_CHANGED")
            complete = {
                **state,
                "phase": "COMPLETE",
                "package_sha256": digest(package),
                "native_expires_at": expires,
            }
            atomic(self.root / "state.json", encode(complete))
            return package


def validate_invitation(
    value: dict[str, Any], installation: str, request: dict[str, Any]
) -> None:
    """Called before any outbound request; supplied trust is not learned online."""
    try:
        if (
            set(value)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "url",
                "ca_certificate",
                "code",
                "operation_id",
                "node_id",
                "request_sha256",
                "configuration_sha256",
                "claim_id",
                "expires_at",
            }
            or value["owner"] != "advance-screening"
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or value["installation_id"] != installation
            or value["request_sha256"] != digest(request)
            or any(value[key] != request[key] for key in ("operation_id", "node_id"))
            or str(uuid.UUID(value["claim_id"])) != value["claim_id"]
            or re.fullmatch(r"[A-Za-z0-9_-]{64}", value["code"]) is None
            or not isinstance(value["ca_certificate"], str)
            or not 0 < len(value["ca_certificate"]) <= 65536
            or type(value["expires_at"]) not in (float, int)
            or not math.isfinite(value["expires_at"])
            or time.time() >= value["expires_at"]
        ):
            raise ValueError
        endpoint(value)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("ASC_INSTALL_BOOTSTRAP_INVITATION_INVALID") from None
