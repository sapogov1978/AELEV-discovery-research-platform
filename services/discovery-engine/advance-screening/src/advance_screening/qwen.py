"""Owned authenticated Qwen site inference; prediction is not model admission."""

from __future__ import annotations

import copy
import http.client
import json
import logging
import re
import socket
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Any, cast

from . import confidence_profile, relevance_profile
from .binary_profile import SCHEMA, SYSTEM, validate
from .compute_transport import TRANSPORT
from .compute_transport import connection as remote_connection
from .environment import getenv
from .events import digest, encode, object_value
from .model_connection import read as read_connection
from .model_input import model_request
from .model_runtime import ModelUnavailable
from .qwen_failures import HOST_REASONS, TRANSIENT_CODES, QwenFailure
from .site_material import Response, expand

MODEL_LOCK = Path(__file__).resolve().parents[2] / "model-lock.json"
LOGGER = logging.getLogger(__name__)


def verify_host_status(
    root: Path,
    model: str,
    engine: str | None,
    adapter: str | None = None,
    *,
    observation: dict[str, Any] | None = None,
    allow_unready: bool = False,
) -> None:
    try:
        status = (
            object_value(json.loads((root / "status.json").read_bytes()))
            if observation is None
            else observation
        )
        state_value = status.get("state")
        if not isinstance(state_value, str):
            raise ValueError("Invalid host state")
        age = (
            datetime.now(UTC) - datetime.fromisoformat(status["updated_at"])
        ).total_seconds()
    except OSError:
        raise QwenFailure("ASC_QWEN_HOST_STATUS_UNAVAILABLE") from None
    except (ValueError, KeyError, TypeError):
        raise QwenFailure("ASC_QWEN_HOST_STATUS_INVALID") from None
    if (
        status.get("owner") != "advance-screening"
        or status.get("model_digest") != model
        or (engine and status.get("engine_digest") != engine)
        or status.get("adapter_digest") != adapter
        or age < -5
    ):
        raise QwenFailure("ASC_QWEN_HOST_IDENTITY_OR_HEARTBEAT_INVALID")
    # STOPPED is a terminal negative observation, not a renewable heartbeat.
    # Its age can never grant readiness or authorize a request to the model.
    if state_value == "STOPPED":
        raise QwenFailure("ASC_QWEN_HOST_STOPPED")
    if age > 30:
        raise QwenFailure("ASC_QWEN_HOST_IDENTITY_OR_HEARTBEAT_INVALID")
    if state_value != "READY" and not allow_unready:
        reason = status.get("reason")
        code = (
            "ASC_QWEN_" + reason
            if isinstance(reason, str) and reason in HOST_REASONS
            else {
                "STARTING": "ASC_QWEN_HOST_STARTING",
                "STOPPED": "ASC_QWEN_HOST_STOPPED",
            }.get(state_value, "ASC_QWEN_HOST_NOT_READY")
        )
        raise QwenFailure(code)


def model_quantization(release: dict[str, Any], source: Path) -> str | None:
    """Describe only weights matched to the release's exact source lock."""
    try:
        lock = object_value(json.loads(source.read_bytes()))
        if digest(encode(lock)) != release["source_lock_digest"]:
            return None
        models = [
            item
            for item in lock["models"]
            if item["sha256"] == release["model_sha256"]
            and item["base_model"] == release["model"]
        ]
        if len(models) != 1:
            return None
        match = re.search(r"-(I?Q[A-Z0-9_]+)\.gguf$", models[0]["file"])
        return match[1] if match else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


class UnixConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(
            getenv("AELEV_ASC_QWEN_SOCKET", "/run/qwen-socket/model.sock")
        )


class ModelClient:
    def __init__(
        self,
        root: Path,
        expected_model: str,
        *,
        descriptor: dict[str, Any] | None = None,
    ) -> None:
        descriptor = (
            read_connection(root) if descriptor is None else copy.deepcopy(descriptor)
        )
        if (
            descriptor.get("owner") != "advance-screening"
            or descriptor.get("model_digest") != expected_model
        ):
            raise ModelUnavailable("ASC_QWEN_CONNECTION_IDENTITY_INVALID")
        self.descriptor, self.root = descriptor, root
        self.attempts: list[dict[str, Any]] = []
        self.expected_engine: str | None = None
        self.expected_adapter: str | None = None
        self.retry_allowed: Callable[[], bool] = lambda: True

    def configuration_current(self) -> bool:
        """A job keeps its snapshot; only the next job may select another one."""
        return read_connection(self.root) == self.descriptor

    def host_status(self, expected_engine: str | None = None) -> None:
        observation = None
        if self.descriptor.get("transport") == TRANSPORT:
            observation = self._request("/v1/runtime/status", None)
            if observation.get("installation_id") != self.descriptor.get(
                "installation_id"
            ):
                raise QwenFailure("ASC_QWEN_CONNECTION_IDENTITY_INVALID")
        verify_host_status(
            self.root,
            self.descriptor["model_digest"],
            expected_engine,
            self.expected_adapter,
            observation=observation,
        )

    def request(
        self, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Retry inference only: same bytes, at most three calls, no Web reads."""
        body = encode(payload) if payload is not None else None
        if body is not None and len(body) > 131072:
            raise ValueError("ASC_QWEN_REQUEST_TOO_LARGE")
        inference = path == "/v1/chat/completions"
        self.attempts = []
        for attempt in range(1, 4 if inference else 2):
            try:
                if attempt > 1:
                    if not self.retry_allowed():
                        raise QwenFailure("ASC_QWEN_RETRY_CANCELLED")
                    self.host_status(self.expected_engine)
                result = self._request(path, body)
                if inference:
                    self.attempts.append({"attempt": attempt, "code": "OK"})
                return result
            except QwenFailure as error:
                # An interrupted request may coincide with the memory guard.
                # Prefer its verified specific cause, never an arbitrary body.
                if str(error) in TRANSIENT_CODES:
                    try:
                        self.host_status(self.expected_engine)
                    except QwenFailure as host_error:
                        error = host_error
                retry = inference and attempt < 3 and str(error) in TRANSIENT_CODES
                delay = (30 if attempt == 1 else 60) if retry else 0
                record = {
                    "attempt": attempt,
                    "code": str(error),
                    "retry_after_seconds": delay,
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "request_digest": digest(body or b""),
                }
                self.attempts.append(record)
                LOGGER.warning(
                    "qwen_request_failed",
                    extra={
                        "operation": "qwen_inference" if inference else "qwen_request",
                        "reason_code": str(error),
                        "attempt_count": attempt,
                        "retry_seconds": delay,
                    },
                )
                if not retry:
                    raise QwenFailure(str(error), self.attempts) from None
                sleep(delay)
        raise AssertionError("Unreachable bounded inference loop")

    def _request(self, path: str, body: bytes | None) -> dict[str, Any]:
        descriptor = self.descriptor
        timeout = 900 if path == "/v1/chat/completions" else 25
        if descriptor.get("transport") == TRANSPORT:
            connection: http.client.HTTPConnection = remote_connection(
                self.root, descriptor, timeout
            )
        elif descriptor.get("transport") == "unix":
            connection = UnixConnection(
                "localhost", timeout=900 if path == "/v1/chat/completions" else 25
            )
        elif (
            descriptor.get("transport") == "desktop-loopback"
            and descriptor.get("host") == "host.docker.internal"
        ):
            connection = http.client.HTTPConnection(
                descriptor["host"],
                descriptor["port"],
                timeout=900 if path == "/v1/chat/completions" else 25,
            )
        else:
            raise ModelUnavailable("ASC_QWEN_TRANSPORT_INVALID")
        try:
            connection.request(
                "POST" if body is not None else "GET",
                path,
                body,
                {
                    "Content-Type": "application/json",
                    **(
                        {"X-Aelev-Installation": str(descriptor["installation_id"])}
                        if descriptor.get("transport") == TRANSPORT
                        else {
                            "Authorization": "Bearer "
                            + (self.root / "api.key").read_text().strip()
                        }
                    ),
                },
            )
            response = connection.getresponse()
            raw = response.read(1048577)
            if len(raw) > 1048576:
                raise QwenFailure("ASC_QWEN_RESPONSE_TOO_LARGE")
            if response.status != 200:
                code = {
                    401: "AUTH_REJECTED",
                    403: "AUTH_REJECTED",
                    429: "RUNTIME_BUSY",
                    502: "UPSTREAM_UNAVAILABLE",
                    503: "RUNTIME_NOT_READY",
                    504: "UPSTREAM_UNAVAILABLE",
                }.get(response.status, "HTTP_ERROR")
                raise QwenFailure("ASC_QWEN_" + code)
            try:
                return object_value(json.loads(raw))
            except (ValueError, TypeError):
                raise QwenFailure("ASC_QWEN_RESPONSE_INVALID") from None
        except ssl.SSLCertVerificationError:
            raise QwenFailure("ASC_QWEN_REMOTE_TLS_REJECTED") from None
        except TimeoutError:
            raise QwenFailure("ASC_QWEN_TIMEOUT") from None
        except ConnectionRefusedError:
            raise QwenFailure("ASC_QWEN_CONNECTION_REFUSED") from None
        except (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected):
            raise QwenFailure("ASC_QWEN_CONNECTION_INTERRUPTED") from None
        except (OSError, http.client.HTTPException):
            raise QwenFailure("ASC_QWEN_TRANSPORT_ERROR") from None
        finally:
            connection.close()


def _release_profile(version: str) -> Any:
    return {
        "QWEN3_SITE_V2": confidence_profile,
        "QWEN3_SITE_V3": relevance_profile,
        "QWEN3_SITE_V4": relevance_profile,
    }.get(version)


def verify_release(
    raw: bytes, expected_digest: str, *, environment: str
) -> dict[str, Any]:
    """Validate the same immutable release without connecting to its executor."""
    if len(raw) > 65536 or digest(raw) != expected_digest:
        raise ModelUnavailable("ASC_QWEN_RELEASE_DIGEST_MISMATCH")
    release = object_value(json.loads(raw))
    profile = _release_profile(release.get("schema_version", ""))
    admitted = release.get("schema_version") == "QWEN3_SITE_V4"
    stand = profile is not None and not admitted
    system = profile.SYSTEM if profile else SYSTEM
    if (
        release.get("schema_version")
        not in {"QWEN3_SITE_V1", "QWEN3_SITE_V2", "QWEN3_SITE_V3", "QWEN3_SITE_V4"}
        or release.get("owner") != "advance-screening"
        or release.get("model") != "Qwen/Qwen3-8B"
        or release.get("admission")
        != (
            "QUALITY_ADMITTED"
            if admitted
            else "STAND_HEURISTIC" if stand else "REVIEW_ONLY"
        )
        or (
            admitted
            and (
                not re.fullmatch(r"[0-9a-f]{64}", release.get("adapter_sha256", ""))
                or not release.get("admission_scopes")
            )
        )
        or (
            profile
            and release.get("routing_policy")
            != (relevance_profile.ADMITTED_POLICY if admitted else profile.POLICY)
        )
        or (stand and environment not in {"local", "test"})
        or release.get("prompt_digest") != digest(system.encode())
        or release.get("context_tokens") != 4096
        or release.get("sampling", {}).get("max_tokens") != 32
    ):
        raise ModelUnavailable("ASC_QWEN_RELEASE_INVALID")
    return release


class QwenScreener:
    """Use one complete site request; retain uncalibrated results for the operator."""

    def __init__(self, path: Path, expected_digest: str) -> None:
        if not path.is_file() or not expected_digest:
            raise ModelUnavailable("ASC_MODEL_NOT_CONFIGURED")
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536 or digest(raw) != expected_digest:
            raise ModelUnavailable("ASC_QWEN_RELEASE_DIGEST_MISMATCH")
        self.load(raw, expected_digest)

    @classmethod
    def selected(cls, raw: bytes, expected_digest: str) -> QwenScreener:
        if len(raw) > 65536 or digest(raw) != expected_digest:
            raise ModelUnavailable("ASC_QWEN_RELEASE_DIGEST_MISMATCH")
        instance = cls.__new__(cls)
        instance.load(raw, expected_digest)
        return instance

    def load(self, raw: bytes, expected_digest: str) -> None:
        release = verify_release(
            raw, expected_digest, environment=getenv("AELEV_ASC_ENVIRONMENT", "")
        )
        profile = _release_profile(release.get("schema_version", ""))
        admitted = release.get("schema_version") == "QWEN3_SITE_V4"
        self.profile = profile
        self.system = profile.SYSTEM if profile else SYSTEM
        self.response_schema = profile.SCHEMA if profile else SCHEMA
        self.validate_response = profile.validate if profile else validate
        self.model_ref = release["model_ref"]
        self.classifier = self  # Identity compatibility with existing worker presence.
        self.bundle_digest = expected_digest
        self.release = release
        self.snapshot_sink: Callable[[str, Response], str] | None = None
        self.client = ModelClient(
            Path(getenv("AELEV_ASC_QWEN_ROOT", "/run/qwen")), release["model_sha256"]
        )
        self.client.expected_engine = release["engine_sha256"]
        self.client.expected_adapter = release.get("adapter_sha256")
        self.info: dict[str, Any] = {
            "name": release["model"],
            "quantization": model_quantization(release, MODEL_LOCK),
            "version": self.model_ref,
            "bundle_digest": expected_digest,
            "admission_status": release["admission"],
            "routing_policy": release.get("routing_policy"),
            "quality_admitted": admitted,
            "training_record_count": release.get("training_record_count", 0),
            "training_corpus_digest": release.get("training_corpus_digest"),
            "languages": sorted(
                {scope["language"] for scope in release.get("admission_scopes", [])}
            ),
            "admitted_profile_count": len(
                {scope["profile_ref"] for scope in release.get("admission_scopes", [])}
            ),
            "admission_id": release.get("training_job_id"),
            "approved_at": None,
        }

    def ready(self) -> None:
        if self.client.descriptor.get("transport") == TRANSPORT:
            self.client.host_status(self.release["engine_sha256"])
        else:
            verify_host_status(
                self.client.root,
                self.release["model_sha256"],
                self.release["engine_sha256"],
                self.release.get("adapter_sha256"),
            )
        if not self.client.request("/v1/models").get("data"):
            raise ModelUnavailable("ASC_QWEN_MODEL_NOT_READY")

    def classify(self, context: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        from .site_gateway import Gateway

        request = model_request(context)
        seed = request["document"]["text"]
        started = monotonic()
        gateway = Gateway()
        snapshots: list[dict[str, str]] = []

        def fetch(url: str) -> Response:
            response = gateway(url)
            if self.snapshot_sink is not None:
                snapshots.append(
                    {
                        "url": url,
                        "snapshot_id": self.snapshot_sink(url, response),
                        "body_digest": digest(response.body),
                    }
                )
            return response

        material = expand(
            {
                "kind": "OWN_QUEUE_UNLABELED",
                "site_url": context["url"],
                "documents": [{"url": context["url"], "text": seed}],
            },
            fetch,
            additional_characters=4000,
        )
        collection_seconds = monotonic() - started
        material["collection"]["snapshot_refs"] = snapshots
        data = {
            "unit": "SITE",
            "policy": request["profile"],
            "site_url": context["url"],
            "coverage": material["coverage"],
            "documents": material["documents"],
        }
        payload = {
            "messages": [
                {"role": "system", "content": self.system},
                {"role": "user", "content": encode(data).decode()},
            ],
            **self.release["sampling"],
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "site_screening",
                    "strict": True,
                    "schema": self.response_schema,
                },
            },
        }
        prompt = self.client.request("/apply-template", payload).get("prompt")
        if not isinstance(prompt, str):
            raise ValueError("ASC_QWEN_TEMPLATE_INVALID")
        tokens = self.client.request(
            "/tokenize", {"content": prompt, "add_special": False}
        ).get("tokens")
        if (
            not isinstance(tokens, list)
            or len(cast(list[object], tokens)) + 32 > self.release["context_tokens"]
        ):
            raise ValueError("ASC_QWEN_CONTEXT_EXCEEDED")
        started = monotonic()
        envelope = self.client.request("/v1/chat/completions", payload)
        answer = json.loads(envelope["choices"][0]["message"]["content"])
        _, errors = self.validate_response(answer)
        if errors or envelope["choices"][0].get("finish_reason") != "stop":
            raise ValueError("ASC_QWEN_BINARY_ANSWER_INVALID")
        documents: list[dict[str, Any]] = []
        for item in material["documents"]:
            document_request = copy.deepcopy(request)
            document_request["document"]["text"] = item["text"]
            documents.append(
                {"url": item["url"], "request": document_request, "response": None}
            )
        outcome, reason = "REVIEW", "QWEN_QUALITY_NOT_ADMITTED"
        if self.profile:
            outcome, reason = self.profile.route(answer, material)
        if self.release.get("admission") == "QUALITY_ADMITTED":
            scopes = self.release["admission_scopes"]
            languages = request["document"].get("languages", [])
            if not languages or not all(
                any(
                    scope["profile_ref"] == request["profile"]["digest"]
                    and scope["language"] == language
                    for scope in scopes
                )
                for language in languages
            ):
                outcome, reason = "REVIEW", "QWEN_PROFILE_OR_LANGUAGE_NOT_ADMITTED"
        return outcome, {
            "classification_stage": "QWEN3_SITE",
            "unit": "SITE",
            "model_ref": self.model_ref,
            "bundle_digest": self.bundle_digest,
            "url": context["url"],
            "policy_ref": context.get("policy_ref"),
            "content_digest": context["material_digest"],
            "model_response": answer,
            "reason_codes": [reason],
            "confidence": answer.get("confidence"),
            "confidence_kind": (
                confidence_profile.POLICY["confidence_kind"]
                if self.profile is confidence_profile
                else None
            ),
            **(
                {
                    "relevance_score": answer["relevance_score"],
                    "score_kind": relevance_profile.POLICY["score_kind"],
                }
                if self.profile is relevance_profile
                else {}
            ),
            "routing_policy": self.release.get("routing_policy"),
            "quality_admitted": self.info["quality_admitted"],
            "collection": material["collection"],
            "documents": documents,
            "input_tokens": len(cast(list[object], tokens)),
            "model_seconds": monotonic() - started,
            "collection_seconds": collection_seconds,
            "request_digest": digest(encode(payload)),
            "request": payload,
            "response": envelope,
            "runtime_attempts": list(self.client.attempts),
        }
