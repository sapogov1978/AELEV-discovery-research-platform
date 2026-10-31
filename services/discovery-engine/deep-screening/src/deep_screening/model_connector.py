"""Owner-local connector for a replaceable Deep Screening model module."""

from __future__ import annotations

import json
import os
import re
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

OWNER = "deep-screening"
TASK = "SENSOR_SURFACE"
STATES = frozenset({"READY", "STARTING", "STOPPED", "BLOCKED"})
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_RESPONSE_BYTES = 1024 * 1024


class ModelConnectorError(RuntimeError):
    """The configured model module did not satisfy the owned contract."""


class ComputeMode(StrEnum):
    """Explicit Deep Screening compute placement selected by its owner."""

    LOCAL_RELEASE = "LOCAL_RELEASE"
    REMOTE_PILOT = "REMOTE_PILOT"


REQUIRED_CAPABILITIES = {
    ComputeMode.LOCAL_RELEASE: frozenset({"INFERENCE", "LORA_ADAPTER"}),
    ComputeMode.REMOTE_PILOT: frozenset({"INFERENCE", "REMOTE_PILOT"}),
}
FORBIDDEN_CAPABILITIES = {
    ComputeMode.LOCAL_RELEASE: frozenset({"REMOTE_PILOT"}),
    ComputeMode.REMOTE_PILOT: frozenset({"LORA_ADAPTER"}),
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@dataclass(frozen=True)
class ModelConnector:
    endpoint: str | None
    release_digest: str | None
    timeout_seconds: float
    max_status_age_seconds: float
    compute_mode: ComputeMode = ComputeMode.LOCAL_RELEASE
    context: ssl.SSLContext | None = None
    inference_timeout_seconds: float | None = None

    @classmethod
    def environment(cls) -> ModelConnector:
        try:
            compute_mode = ComputeMode(
                os.environ.get(
                    "AELEV_DSS_COMPUTE_MODE", ComputeMode.LOCAL_RELEASE
                ).strip()
            )
        except ValueError as error:
            raise ValueError("DSS_COMPUTE_MODE_INVALID") from error
        endpoint = os.environ.get("AELEV_DSS_MODEL_ENDPOINT", "").strip()
        release = os.environ.get("AELEV_DSS_MODEL_RELEASE_DIGEST", "").strip()
        if not endpoint:
            return cls(None, None, 2.0, 30.0, compute_mode)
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
        context: ssl.SSLContext | None = None
        if parsed.scheme == "https":
            root = os.environ["AELEV_DSS_MODEL_CLIENT_SECRET_ROOT"]
            context = ssl.create_default_context(cafile=os.path.join(root, "ca.crt"))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(
                os.path.join(root, "client.crt"),
                os.path.join(root, "client.key"),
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
            compute_mode=compute_mode,
            context=context,
            inference_timeout_seconds=float(
                os.environ.get(
                    "AELEV_DSS_MODEL_INFERENCE_TIMEOUT_SECONDS",
                    os.environ.get("AELEV_DSS_MODEL_TIMEOUT_SECONDS", "5"),
                )
            ),
        )

    @property
    def required_capabilities(self) -> frozenset[str]:
        """Return the closed capability set for the configured mode."""
        return REQUIRED_CAPABILITIES[self.compute_mode]

    def _request(self, path: str, body: bytes | None = None) -> dict[str, object]:
        if self.endpoint is None:
            raise ModelConnectorError("DSS_MODEL_NOT_CONFIGURED")
        handlers: list[Any] = [ProxyHandler({}), NoRedirect()]
        if self.context is not None:
            handlers.append(HTTPSHandler(context=self.context))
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
        except (OSError, URLError) as error:
            raise ModelConnectorError("DSS_MODEL_UNREACHABLE") from error
        with response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if response.status != 200 or len(payload) > MAX_RESPONSE_BYTES:
                raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        try:
            decoded = cast(object, json.loads(payload))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID") from error
        if not isinstance(decoded, dict):
            raise ModelConnectorError("DSS_MODEL_RESPONSE_INVALID")
        return cast(dict[str, object], decoded)

    def status(self) -> dict[str, object]:
        if self.endpoint is None:
            return self._unavailable("NOT_CONFIGURED", "DSS_MODEL_NOT_CONFIGURED")
        try:
            value = self._request("/v1/status")
            return self._validate_status(value)
        except ModelConnectorError as error:
            return self._unavailable("UNREACHABLE", str(error))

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
            or not self.required_capabilities.issubset(typed_capabilities)
            or not FORBIDDEN_CAPABILITIES[self.compute_mode].isdisjoint(
                typed_capabilities
            )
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
        age = (datetime.now(UTC) - observed).total_seconds()
        if observed.tzinfo is None or age < -5 or age > self.max_status_age_seconds:
            raise ModelConnectorError("DSS_MODEL_STATUS_STALE")
        return {
            "compute_mode": self.compute_mode.value,
            "state": value["state"],
            "blocker": value.get("blocker"),
            "release_digest": value["release_digest"],
            "capabilities": sorted(set(typed_capabilities)),
            "observed_at": value["observed_at"],
        }

    def _unavailable(self, state: str, blocker: str) -> dict[str, object]:
        return {
            "compute_mode": self.compute_mode.value,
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
        request = {
            "schema_version": 1,
            "owner": OWNER,
            "task": TASK,
            "request_id": request_id,
            "release_digest": self.release_digest,
            "input": payload,
        }
        value = self._request(
            "/v1/infer",
            json.dumps(request, sort_keys=True, separators=(",", ":")).encode(),
        )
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
