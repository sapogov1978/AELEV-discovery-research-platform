"""Owner-local connector for a replaceable Deep Screening model module."""

from __future__ import annotations

import json
import os
import re
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from . import compute_admission
from .compute_identity import (
    ClientIdentity,
    IdentityHTTPSHandler,
    IdentityUnavailable,
    PeerIdentityRejected,
)
from .compute_journal import Submission
from .contracts import encode

OWNER = "deep-screening"
TASK = "SENSOR_SURFACE"
STATES = frozenset({"READY", "STARTING", "STOPPED", "BLOCKED"})
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_RESPONSE_BYTES = 1024 * 1024
READINESS_HEADER = "X-AELEV-Compute-Readiness"


class ModelConnectorError(RuntimeError):
    """The configured model module did not satisfy the owned contract."""


REQUIRED_CAPABILITIES = frozenset({"INFERENCE"})
COMPUTE_MODE = "OPAQUE_PROVIDER"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@dataclass(frozen=True)
class ModelConnector:
    endpoint: str | None
    release_digest: str | None
    timeout_seconds: float
    max_status_age_seconds: float
    context: ssl.SSLContext | None = None
    inference_timeout_seconds: float | None = None
    identity: ClientIdentity | None = None
    submission: Submission | None = None

    @classmethod
    def environment(cls) -> ModelConnector:
        endpoint = os.environ.get("AELEV_DSS_MODEL_ENDPOINT", "").strip()
        release = os.environ.get("AELEV_DSS_MODEL_RELEASE_DIGEST", "").strip()
        if not endpoint:
            return cls(None, None, 2.0, 30.0)
        if not DIGEST.fullmatch(release):
            raise ValueError("DSS_MODEL_RELEASE_DIGEST_INVALID")
        parsed = urlsplit(endpoint)
        environment = os.environ.get("AELEV_DSS_ENVIRONMENT", "local")
        local_http = (
            environment == "local"
            and parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or parsed.scheme not in {"http", "https"}
            or (parsed.scheme == "http" and not local_http)
        ):
            raise ValueError("DSS_MODEL_ENDPOINT_INVALID")
        identity: ClientIdentity | None = None
        if parsed.scheme == "https":
            root = os.environ.get("AELEV_DSS_MODEL_CLIENT_SECRET_ROOT", "").strip()
            lifecycle = os.environ.get(
                "AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG", ""
            ).strip()
            identity = ClientIdentity(
                Path(root) if root else None,
                environment,
                Path(lifecycle) if lifecycle else None,
            )
        return cls(
            endpoint=endpoint.rstrip("/"),
            release_digest=release,
            timeout_seconds=float(
                os.environ.get("AELEV_DSS_MODEL_TIMEOUT_SECONDS", "5")
            ),
            max_status_age_seconds=float(
                os.environ.get("AELEV_DSS_MODEL_STATUS_TTL_SECONDS", "30")
            ),
            identity=identity,
            inference_timeout_seconds=float(
                os.environ.get(
                    "AELEV_DSS_MODEL_INFERENCE_TIMEOUT_SECONDS",
                    os.environ.get("AELEV_DSS_MODEL_TIMEOUT_SECONDS", "5"),
                )
            ),
        )

    @property
    def required_capabilities(self) -> frozenset[str]:
        """Return the provider-neutral task capabilities exposed to DRP."""
        return REQUIRED_CAPABILITIES

    def _request(self, path: str, body: bytes | None = None) -> dict[str, object]:
        if self.endpoint is None:
            raise ModelConnectorError("DSS_MODEL_NOT_CONFIGURED")
        handlers: list[Any] = [ProxyHandler({}), NoRedirect()]
        if urlsplit(self.endpoint).scheme == "https":
            if self.identity is None:
                raise ModelConnectorError("DSS_MODEL_CREDENTIALS_UNAVAILABLE")
            try:
                context, peer_id = self.identity.current()
            except IdentityUnavailable:
                raise ModelConnectorError("DSS_MODEL_CREDENTIALS_UNAVAILABLE") from None
            handlers.append(IdentityHTTPSHandler(context, peer_id))
        request = Request(
            self.endpoint + path,
            data=body,
            method="POST" if body is not None else "GET",
            headers={"Content-Type": "application/json"} if body is not None else {},
        )
        try:
            timeout = (
                self.inference_timeout_seconds
                if body is not None and self.inference_timeout_seconds is not None
                else self.timeout_seconds
            )
            response = build_opener(*handlers).open(request, timeout=timeout)
        except HTTPError as error:
            response = error
        except URLError as error:
            if isinstance(error.reason, PeerIdentityRejected):
                raise ModelConnectorError("DSS_MODEL_PEER_IDENTITY_REJECTED") from None
            raise ModelConnectorError("DSS_MODEL_UNREACHABLE") from error
        except (OSError, HTTPException) as error:
            raise ModelConnectorError("DSS_MODEL_UNREACHABLE") from error
        try:
            with response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
                status_code = response.status
                readiness_header = (
                    response.headers.get(READINESS_HEADER)
                    if path == "/readyz"
                    else None
                )
                if len(payload) > MAX_RESPONSE_BYTES or (
                    status_code != 200 and (path != "/readyz" or status_code != 503)
                ):
                    raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        except (OSError, HTTPException) as error:
            raise ModelConnectorError("DSS_MODEL_UNREACHABLE") from error
        try:
            decoded = cast(object, json.loads(payload))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID") from error
        if not isinstance(decoded, dict):
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        if path != "/readyz":
            return cast(dict[str, object], decoded)
        if readiness_header is None:
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        try:
            readiness = cast(object, json.loads(readiness_header))
        except (ValueError, TypeError):
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID") from None
        if not isinstance(readiness, dict):
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        ready = status_code == 200
        expected_body = (
            {"status": "ready"} if ready else {"detail": readiness.get("blocker")}
        )
        if decoded != expected_body or ready != (readiness.get("state") == "READY"):
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        return cast(dict[str, object], readiness)

    def status(self) -> dict[str, object]:
        if self.endpoint is None:
            return self._unavailable("NOT_CONFIGURED", "DSS_MODEL_NOT_CONFIGURED")
        try:
            value = self._request("/readyz")
            validated = self._validate_status(value)
        except ModelConnectorError as error:
            return self._unavailable("UNREACHABLE", str(error))
        if validated["state"] != "READY":
            return validated
        try:
            admission = self._admission()
        except compute_admission.AdmissionError as error:
            return {
                **validated,
                "provider_state": "READY",
                "state": "BLOCKED",
                "blocker": str(error),
                "admission_status": "NOT_ADMITTED",
            }
        return {
            **validated,
            "provider_state": "READY",
            "admission_status": "QUALITY_ADMITTED",
            "admission_id": admission.admission_id,
            "admission_digest": admission.digest,
            "image_digest": admission.image_digest,
        }

    def _admission(self) -> compute_admission.Admission:
        from .research import INSTRUCTION_DIGEST

        admission = compute_admission.environment(self.release_digest or "")
        admission.require_scope(INSTRUCTION_DIGEST)
        return admission

    def _validate_status(self, value: dict[str, object]) -> dict[str, object]:
        capabilities = value.get("capabilities")
        typed_capabilities = (
            [item for item in cast(list[object], capabilities) if isinstance(item, str)]
            if isinstance(capabilities, list)
            else []
        )
        if (
            value.get("schema_version") != 1
            or value.get("owner") != OWNER
            or value.get("task") != TASK
            or value.get("release_digest") != self.release_digest
            or value.get("state") not in STATES
            or not isinstance(capabilities, list)
            or len(typed_capabilities) != len(cast(list[object], capabilities))
            or frozenset(typed_capabilities) != self.required_capabilities
            or not isinstance(value.get("observed_at"), str)
        ):
            raise ModelConnectorError("DSS_MODEL_IDENTITY_OR_CAPABILITY_INVALID")
        observed_at = value["observed_at"]
        if not isinstance(observed_at, str):
            raise ModelConnectorError("DSS_MODEL_STATUS_INVALID")
        try:
            observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        except ValueError as error:
            raise ModelConnectorError("DSS_MODEL_STATUS_INVALID") from error
        if observed.tzinfo is None:
            raise ModelConnectorError("DSS_MODEL_STATUS_INVALID")
        age = (datetime.now(UTC) - observed).total_seconds()
        if age < -5 or age > self.max_status_age_seconds:
            raise ModelConnectorError("DSS_MODEL_STATUS_STALE")
        return {
            "compute_mode": COMPUTE_MODE,
            "state": value["state"],
            "blocker": value.get("blocker"),
            "release_digest": value["release_digest"],
            "capabilities": sorted(set(typed_capabilities)),
            "observed_at": value["observed_at"],
        }

    def _unavailable(self, state: str, blocker: str) -> dict[str, object]:
        return {
            "compute_mode": COMPUTE_MODE,
            "state": state,
            "blocker": blocker,
            "release_digest": None,
            "capabilities": sorted(self.required_capabilities),
            "observed_at": None,
        }

    def infer(self, request_id: str, payload: dict[str, object]) -> dict[str, object]:
        status = self.status()
        if status["state"] != "READY":
            raise ModelConnectorError(str(status["blocker"] or "DSS_MODEL_NOT_READY"))
        try:
            self._admission().require_scope(payload.get("instruction_digest"))
        except compute_admission.AdmissionError as error:
            raise ModelConnectorError(str(error)) from None
        request = {
            "schema_version": 1,
            "owner": OWNER,
            "task": TASK,
            "request_id": request_id,
            "release_digest": self.release_digest,
            "input": payload,
        }
        body = encode(request)
        if len(body) > 1024 * 1024:
            raise ModelConnectorError("DSS_MODEL_REQUEST_TOO_LARGE")
        if self.submission is not None:
            self.submission.before_send(body)
        try:
            value = self._request("/v1/analyze", body)
        except ModelConnectorError as error:
            if self.submission is not None and str(error) in {
                "DSS_MODEL_CREDENTIALS_UNAVAILABLE",
                "DSS_MODEL_PEER_IDENTITY_REJECTED",
            }:
                self.submission.not_sent(str(error))
            raise
        if self.submission is not None:
            self.submission.received(value)
        if (
            value.get("schema_version") != 1
            or value.get("owner") != OWNER
            or value.get("task") != TASK
            or value.get("request_id") != request_id
            or value.get("release_digest") != self.release_digest
            or not isinstance(value.get("output"), dict)
        ):
            raise ModelConnectorError("DSS_MODEL_RESULT_INVALID")
        return value


def platform_state(status: dict[str, object]) -> str:
    if status.get("state") == "READY":
        return "ONLINE"
    if status.get("state") in {"NOT_CONFIGURED", "STOPPED", "BLOCKED"}:
        return "OFFLINE"
    return "UNKNOWN"
