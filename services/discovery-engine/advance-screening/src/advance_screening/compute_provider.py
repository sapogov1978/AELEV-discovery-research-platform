"""Opaque compute provider boundary for Advance Screening."""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from time import monotonic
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
from .events import digest, encode, object_value
from .model_input import model_request
from .model_runtime import ModelUnavailable
from .site_material import Response, expand

OWNER = "advance-screening"
TASK = "SITE_RELEVANCE"
CAPABILITIES = frozenset({"INFERENCE"})
STATES = frozenset({"READY", "STARTING", "STOPPED", "BLOCKED"})
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_RESPONSE_BYTES = 1024 * 1024
READINESS_HEADER = "X-AELEV-Compute-Readiness"


def release_identity(value: str) -> str:
    return value if value.startswith("sha256:") else "sha256:" + value


class ProviderFailure(ModelUnavailable):
    """Bounded provider failure with no implementation disclosure."""

    def __init__(self, code: str, attempts: list[dict[str, Any]] | None = None) -> None:
        safe = code if code.startswith("ASC_COMPUTE_") else "ASC_COMPUTE_UNAVAILABLE"
        super().__init__(safe)
        self.attempts = list(attempts or [])


def safe_code(error: Exception) -> str:
    value = str(error)
    return value if value.startswith("ASC_COMPUTE_") else "ASC_COMPUTE_UNAVAILABLE"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def verify_release(
    raw: bytes, expected_digest: str, **_ignored: object
) -> dict[str, Any]:
    """Validate a provider-neutral owner release descriptor."""
    if len(raw) > 65536 or release_identity(digest(raw)) != release_identity(
        expected_digest
    ):
        raise ProviderFailure("ASC_COMPUTE_RELEASE_DIGEST_MISMATCH")
    try:
        release = object_value(json.loads(raw))
    except (ValueError, TypeError):
        raise ProviderFailure("ASC_COMPUTE_RELEASE_INVALID") from None
    if (
        release.get("schema_version") != 1
        or release.get("owner") != OWNER
        or release.get("task") != TASK
        or release.get("capabilities") != ["INFERENCE"]
        or release.get("admission", "NOT_ADMITTED")
        not in {"NOT_ADMITTED", "QUALITY_ADMITTED"}
        or type(release.get("semantic_contract_version", 1)) is not int
        or release.get("semantic_contract_version", 1) not in {1, 2}
        or set(release)
        - {
            "schema_version",
            "owner",
            "task",
            "capabilities",
            "admission",
            "admission_scopes",
            "semantic_contract_version",
        }
    ):
        raise ProviderFailure("ASC_COMPUTE_RELEASE_INVALID")
    scopes = release.get("admission_scopes", [])
    if release.get("admission") == "QUALITY_ADMITTED" and not isinstance(scopes, list):
        raise ProviderFailure("ASC_COMPUTE_RELEASE_INVALID")
    return release


def validate_activity(answer: dict[str, Any], documents: list[dict[str, Any]]) -> None:
    """Check consistency and current-document support, never relabel a model."""
    raw_response = answer.get("model_response")
    if not isinstance(raw_response, dict):
        raise ProviderFailure("ASC_COMPUTE_ACTIVITY_RESULT_INVALID")
    response = cast(dict[str, Any], raw_response)
    if set(response) != {
        "matches_policy",
        "relevance_score",
        "rationale",
        "site_state",
        "activity_evidence",
    }:
        raise ProviderFailure("ASC_COMPUTE_ACTIVITY_RESULT_INVALID")
    state, outcome = response["site_state"], answer.get("outcome")
    raw_evidence = response["activity_evidence"]
    if not isinstance(raw_evidence, list):
        raise ProviderFailure("ASC_COMPUTE_ACTIVITY_RESULT_INVALID")
    evidence = cast(list[object], raw_evidence)
    if (
        state not in {"ACTIVE", "CLOSED", "UNKNOWN"}
        or (state == "CLOSED" and outcome != "REJECT")
        or (state == "UNKNOWN" and outcome != "REVIEW")
        or (
            outcome == "ACCEPT"
            and (state != "ACTIVE" or response["matches_policy"] is not True)
        )
        or len(evidence) > 4
        or (state in {"ACTIVE", "CLOSED"} and not evidence)
    ):
        raise ProviderFailure("ASC_COMPUTE_ACTIVITY_RESULT_INVALID")
    current = {item["url"]: " ".join(item["text"].split()) for item in documents}
    for raw_item in evidence:
        if not isinstance(raw_item, dict):
            raise ProviderFailure("ASC_COMPUTE_ACTIVITY_EVIDENCE_INVALID")
        item = cast(dict[str, Any], raw_item)
        if set(item) != {"evidence_url", "excerpt"}:
            raise ProviderFailure("ASC_COMPUTE_ACTIVITY_EVIDENCE_INVALID")
        url, excerpt = item["evidence_url"], item["excerpt"]
        if (
            not isinstance(url, str)
            or url not in current
            or not isinstance(excerpt, str)
            or not excerpt.strip()
            or len(excerpt) > 2000
            or " ".join(excerpt.split()) not in current[url]
        ):
            raise ProviderFailure("ASC_COMPUTE_ACTIVITY_EVIDENCE_INVALID")


class ProviderClient:
    def __init__(self, release_digest: str) -> None:
        endpoint = os.environ.get("AELEV_ASC_COMPUTE_ENDPOINT", "").strip()
        if not endpoint or not DIGEST.fullmatch(release_digest):
            raise ProviderFailure("ASC_COMPUTE_NOT_CONFIGURED")
        parsed = urlsplit(endpoint)
        local_http = (
            os.environ.get("AELEV_ASC_ENVIRONMENT", "local") == "local"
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
            raise ProviderFailure("ASC_COMPUTE_ENDPOINT_INVALID")
        self.environment = os.environ.get("AELEV_ASC_ENVIRONMENT", "local")
        self.secret_root = os.environ.get(
            "AELEV_ASC_COMPUTE_CLIENT_SECRET_ROOT", ""
        ).strip()
        self.identity = (
            ClientIdentity(
                Path(self.secret_root) if self.secret_root else None,
                self.environment,
                (
                    Path(
                        os.environ[
                            "AELEV_ASC_COMPUTE_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG"
                        ]
                    )
                    if os.environ.get(
                        "AELEV_ASC_COMPUTE_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG"
                    )
                    else None
                ),
            )
            if parsed.scheme == "https"
            else None
        )
        self.endpoint = endpoint.rstrip("/")
        self.release_digest = release_digest
        self.timeout = float(os.environ.get("AELEV_ASC_COMPUTE_TIMEOUT_SECONDS", "30"))
        self.inference_timeout = float(
            os.environ.get("AELEV_ASC_COMPUTE_INFERENCE_TIMEOUT_SECONDS", "90")
        )
        self.max_status_age = float(
            os.environ.get("AELEV_ASC_COMPUTE_STATUS_TTL_SECONDS", "30")
        )
        self.attempts: list[dict[str, Any]] = []
        self.submission: Submission | None = None
        self.retry_allowed: Callable[[], bool] = lambda: True

    def configuration_current(self) -> bool:
        return (
            os.environ.get("AELEV_ASC_COMPUTE_ENDPOINT", "").strip().rstrip("/")
            == self.endpoint
            and os.environ.get("AELEV_ASC_ENVIRONMENT", "local") == self.environment
            and os.environ.get("AELEV_ASC_COMPUTE_CLIENT_SECRET_ROOT", "").strip()
            == self.secret_root
        )

    def _request(self, path: str, body: bytes | None = None) -> dict[str, Any]:
        handlers: list[Any] = [ProxyHandler({}), NoRedirect()]
        if self.identity is not None:
            try:
                context, peer_id = self.identity.current()
            except IdentityUnavailable:
                raise ProviderFailure("ASC_COMPUTE_CREDENTIALS_UNAVAILABLE") from None
            handlers.append(IdentityHTTPSHandler(context, peer_id))
        request = Request(
            self.endpoint + path,
            data=body,
            method="POST" if body is not None else "GET",
            headers={"Content-Type": "application/json"} if body is not None else {},
        )
        try:
            response = build_opener(*handlers).open(
                request,
                timeout=self.inference_timeout if body is not None else self.timeout,
            )
        except HTTPError as error:
            response = error
        except URLError as error:
            if isinstance(error.reason, PeerIdentityRejected):
                raise ProviderFailure("ASC_COMPUTE_PEER_IDENTITY_REJECTED") from None
            raise ProviderFailure("ASC_COMPUTE_UNREACHABLE") from error
        except (OSError, HTTPException) as error:
            raise ProviderFailure("ASC_COMPUTE_UNREACHABLE") from error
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
                    raise ProviderFailure("ASC_COMPUTE_RESPONSE_INVALID")
        except (OSError, HTTPException) as error:
            raise ProviderFailure("ASC_COMPUTE_UNREACHABLE") from error
        try:
            value = object_value(json.loads(payload))
        except (UnicodeDecodeError, ValueError, TypeError):
            raise ProviderFailure("ASC_COMPUTE_RESPONSE_INVALID") from None
        if path != "/readyz":
            return value
        if readiness_header is None:
            raise ProviderFailure("ASC_COMPUTE_RESPONSE_INVALID")
        try:
            readiness = object_value(json.loads(readiness_header))
        except (ValueError, TypeError):
            raise ProviderFailure("ASC_COMPUTE_RESPONSE_INVALID") from None
        ready = status_code == 200
        expected_body = (
            {"status": "ready"} if ready else {"detail": readiness.get("blocker")}
        )
        if value != expected_body or ready != (readiness.get("state") == "READY"):
            raise ProviderFailure("ASC_COMPUTE_RESPONSE_INVALID")
        return readiness

    def status(self) -> dict[str, Any]:
        value = self._request("/readyz")
        capabilities = value.get("capabilities")
        if (
            value.get("schema_version") != 1
            or value.get("owner") != OWNER
            or value.get("task") != TASK
            or value.get("release_digest") != self.release_digest
            or value.get("state") not in STATES
            or capabilities != ["INFERENCE"]
            or not isinstance(value.get("observed_at"), str)
        ):
            raise ProviderFailure("ASC_COMPUTE_IDENTITY_OR_CAPABILITY_INVALID")
        try:
            observed = datetime.fromisoformat(
                cast(str, value["observed_at"]).replace("Z", "+00:00")
            )
        except ValueError:
            raise ProviderFailure("ASC_COMPUTE_STATUS_INVALID") from None
        if observed.tzinfo is None:
            raise ProviderFailure("ASC_COMPUTE_STATUS_INVALID")
        age = (datetime.now(UTC) - observed).total_seconds()
        if age < -5 or age > self.max_status_age:
            raise ProviderFailure("ASC_COMPUTE_STATUS_STALE")
        return value

    def infer(self, request_id: str, value: dict[str, Any]) -> dict[str, Any]:
        self.attempts = []
        raw = encode(
            {
                "schema_version": 1,
                "owner": OWNER,
                "task": TASK,
                "request_id": request_id,
                "release_digest": self.release_digest,
                "input": value,
            }
        )
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderFailure("ASC_COMPUTE_REQUEST_TOO_LARGE")
        if self.submission is not None:
            self.submission.before_send(raw)
        try:
            result = self._request("/v1/analyze", raw)
        except ProviderFailure as error:
            if self.submission is not None and str(error) in {
                "ASC_COMPUTE_CREDENTIALS_UNAVAILABLE",
                "ASC_COMPUTE_PEER_IDENTITY_REJECTED",
            }:
                self.submission.not_sent(str(error))
            raise
        if self.submission is not None:
            self.submission.received(result)
        if (
            result.get("schema_version") != 1
            or result.get("owner") != OWNER
            or result.get("task") != TASK
            or result.get("request_id") != request_id
            or result.get("release_digest") != self.release_digest
            or not isinstance(result.get("output"), dict)
        ):
            raise ProviderFailure("ASC_COMPUTE_RESULT_INVALID")
        self.attempts.append(
            {"attempt": 1, "code": "OK", "request_digest": digest(raw)}
        )
        return object_value(result["output"])


class OpaqueComputeProvider:
    """Collect owner material and delegate only inference to an opaque release."""

    def __init__(self, path: Path, expected_digest: str) -> None:
        if not path.is_file() or not expected_digest:
            raise ProviderFailure("ASC_COMPUTE_NOT_CONFIGURED")
        raw = path.read_bytes()
        self.load(raw, expected_digest)

    @classmethod
    def selected(cls, raw: bytes, expected_digest: str) -> OpaqueComputeProvider:
        instance = cls.__new__(cls)
        instance.load(raw, expected_digest)
        return instance

    def load(self, raw: bytes, expected_digest: str) -> None:
        self.release = verify_release(raw, expected_digest)
        self.bundle_digest = expected_digest
        self.model_ref = "opaque-provider@" + expected_digest
        self.classifier = self
        provider_release = release_identity(expected_digest)
        self.client = ProviderClient(provider_release)
        self.snapshot_sink: Callable[[str, Response], str] | None = None
        self.admission: compute_admission.Admission | None = None
        self.info = {
            "name": "opaque-provider",
            "version": provider_release,
            "bundle_digest": expected_digest,
            "admission_status": "NOT_ADMITTED",
            "quality_admitted": False,
            "capabilities": ["INFERENCE"],
        }

    def ready(self) -> None:
        self.admission = None
        self.info.update(admission_status="NOT_ADMITTED", quality_admitted=False)
        for key in ("admission_id", "admission_digest", "image_digest"):
            self.info.pop(key, None)
        if self.release.get("semantic_contract_version", 1) != 2:
            raise ProviderFailure("ASC_COMPUTE_SEMANTIC_CONTRACT_REQUIRED")
        if self.client.status()["state"] != "READY":
            raise ProviderFailure("ASC_COMPUTE_NOT_READY")
        try:
            self.admission = compute_admission.environment(self.client.release_digest)
        except compute_admission.AdmissionError as error:
            raise ProviderFailure(str(error)) from None
        self.info.update(
            admission_status="QUALITY_ADMITTED",
            quality_admitted=True,
            admission_id=self.admission.admission_id,
            admission_digest=self.admission.digest,
            image_digest=self.admission.image_digest,
        )

    @property
    def policy_refs(self) -> tuple[str, ...]:
        return self.admission.scopes if self.admission is not None else ()

    def classify(self, context: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        from .site_gateway import Gateway

        if self.release.get("semantic_contract_version", 1) != 2:
            raise ProviderFailure("ASC_COMPUTE_SEMANTIC_CONTRACT_REQUIRED")
        self.ready()
        assert self.admission is not None
        try:
            self.admission.require_scope(context.get("policy_ref"))
        except compute_admission.AdmissionError as error:
            raise ProviderFailure(str(error)) from None
        request = model_request(context)
        seed = request["document"]["text"]
        observed_at = datetime.now(UTC).isoformat()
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
        provider_input = {
            "unit": "SITE",
            "semantic_profile": "site-relevance-evidence-v2",
            "policy_ref": context["policy_ref"],
            "observed_at": observed_at,
            "policy": request["profile"],
            "site_url": context["url"],
            "coverage": material["coverage"],
            "documents": material["documents"],
        }
        if context.get("quality_feedback") is not None:
            provider_input["quality_feedback"] = context["quality_feedback"]
        started = monotonic()
        request_id = str(context.get("decision_id") or context["material_digest"])
        answer = self.client.infer(request_id, provider_input)
        outcome = answer.get("outcome")
        model_response = answer.get("model_response")
        reason_codes = answer.get("reason_codes")
        if (
            outcome not in {"ACCEPT", "REJECT", "REVIEW"}
            or not isinstance(model_response, dict)
            or not isinstance(reason_codes, list)
            or not reason_codes
            or any(
                not isinstance(item, str) or not item
                for item in cast(list[object], reason_codes)
            )
        ):
            raise ProviderFailure("ASC_COMPUTE_RESULT_INVALID")
        validate_activity(answer, material["documents"])
        documents: list[dict[str, Any]] = []
        for item in material["documents"]:
            document_request = copy.deepcopy(request)
            document_request["document"]["text"] = item["text"]
            documents.append(
                {"url": item["url"], "request": document_request, "response": None}
            )
        return cast(str, outcome), {
            "classification_stage": "OPAQUE_PROVIDER_SITE",
            "unit": "SITE",
            "model_ref": self.model_ref,
            "bundle_digest": self.bundle_digest,
            "url": context["url"],
            "policy_ref": context.get("policy_ref"),
            "content_digest": context["material_digest"],
            "model_response": model_response,
            "reason_codes": reason_codes,
            "confidence": answer.get("confidence"),
            "quality_admitted": self.info["quality_admitted"],
            "admission_id": self.admission.admission_id,
            "admission_digest": self.admission.digest,
            "provider_image_digest": self.admission.image_digest,
            "collection": material["collection"],
            "documents": documents,
            "model_seconds": monotonic() - started,
            "collection_seconds": collection_seconds,
            "request_digest": digest(encode(provider_input)),
            "request": provider_input,
            "response": {"output": answer},
            "runtime_attempts": list(self.client.attempts),
        }
