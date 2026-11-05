"""Installation-only, one-use enrollment bound to one preapproved compute host."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .compute_transport import origin
from .events import encode, object_value
from .installation_pki import atomic, authority, sign_request


class Enrollment:
    """Run inside a single installation operator, not a worker or public API."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def initialize(
        self, installation_id: str, enrollment_url: str, compute_url: str
    ) -> None:
        for url in (enrollment_url, compute_url):
            origin(
                {
                    "owner": "advance-screening",
                    "installation_id": installation_id,
                    "url": url,
                }
            )
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        state_path = self.root / "enrollment.json"
        if state_path.exists():
            state = object_value(json.loads(state_path.read_bytes()))
            if any(
                state.get(name) != value
                for name, value in (
                    ("owner", "advance-screening"),
                    ("installation_id", installation_id),
                    ("enrollment_url", enrollment_url),
                    ("compute_url", compute_url),
                )
            ):
                raise ValueError("ASC_INSTALL_EXISTING_ENROLLMENT_DIFFERS")
            return
        authority(self.root / "issuer", installation_id)
        token = secrets.token_urlsafe(48)
        state = {
            "schema_version": 1,
            "owner": "advance-screening",
            "installation_id": installation_id,
            "enrollment_url": enrollment_url,
            "compute_url": compute_url,
            "token_digest": hashlib.sha256(token.encode()).hexdigest(),
            "expires_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
            "receipt": None,
        }
        # Persist the same invitation first so a crash never loses a usable token.
        invitation = self.root / "invitation.json"
        if invitation.exists():
            previous = object_value(json.loads(invitation.read_bytes()))
            if any(
                previous.get(name) != state[name]
                for name in (
                    "owner",
                    "installation_id",
                    "enrollment_url",
                    "compute_url",
                )
            ):
                raise ValueError("ASC_INSTALL_INVITATION_DIFFERS")
            token = previous["token"]
            state["token_digest"] = hashlib.sha256(token.encode()).hexdigest()
            state["expires_at"] = previous["expires_at"]
        else:
            atomic(
                invitation,
                encode(
                    {
                        **{
                            name: state[name]
                            for name in (
                                "schema_version",
                                "owner",
                                "installation_id",
                                "enrollment_url",
                                "compute_url",
                                "expires_at",
                            )
                        },
                        "ca_certificate": (self.root / "issuer/ca.crt").read_text(),
                        "token": token,
                    }
                ),
            )
        atomic(state_path, encode(state))

    def enroll(self, token: str, server_csr: bytes, agent_csr: bytes) -> dict[str, Any]:
        """Commit exact public results before ACK; same request is idempotent."""
        import fcntl

        with (self.root / "enrollment.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            path = self.root / "enrollment.json"
            state = object_value(json.loads(path.read_bytes()))
            if not hmac.compare_digest(
                hashlib.sha256(token.encode()).hexdigest(), state["token_digest"]
            ):
                raise ValueError("ASC_INSTALL_ENROLLMENT_REJECTED")
            request_digest = hashlib.sha256(
                encode([server_csr.decode(), agent_csr.decode()])
            ).hexdigest()
            receipt = state["receipt"]
            if receipt is not None:
                if receipt["request_digest"] != request_digest:
                    raise ValueError("ASC_INSTALL_ENROLLMENT_ALREADY_USED")
                return object_value(receipt)
            if datetime.fromisoformat(state["expires_at"]) <= datetime.now(UTC):
                raise ValueError("ASC_INSTALL_ENROLLMENT_EXPIRED")
            install = state["installation_id"]
            receipt = {
                "owner": "advance-screening",
                "installation_id": install,
                "compute_url": state["compute_url"],
                "request_digest": request_digest,
                "server_certificate": sign_request(
                    server_csr,
                    self.root / "issuer",
                    common_name="advance-screening-compute",
                    uri="spiffe://drp.local/advance-screening/compute/" + install,
                    server_name=origin({**state, "url": state["compute_url"]})[0],
                ).decode(),
                "agent_certificate": sign_request(
                    agent_csr,
                    self.root / "issuer",
                    common_name="advance-screening-enrollment-agent",
                    uri="spiffe://drp.local/advance-screening/compute/" + install,
                ).decode(),
                "ca_certificate": (self.root / "issuer/ca.crt").read_text(),
            }
            atomic(path, encode({**state, "receipt": receipt}))
            return receipt
