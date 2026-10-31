"""Idempotent same-owner mTLS learning transport; no shared host filesystem."""

from __future__ import annotations

import http.client
import json
import re
from pathlib import Path
from typing import Any

from . import compute_transport
from .events import object_value
from .learning_bridge import ComponentStateInvalid, LearningBridge
from .model_connection import public as public_connection
from .model_connection import read as read_connection
from .model_runtime import ModelUnavailable
from .training_protocol import (
    CUDA_PROFILE,
    MAX_PLAN_BYTES,
    NATIVE_STATES,
    OWNER,
    PROFILE,
    TrainingProfile,
    checksum,
    encoded,
    identifier,
    validate_plan,
)


class RemoteLearningBridge(LearningBridge):
    @property
    def binding(self) -> dict[str, Any]:
        return {
            "owner": OWNER,
            "schema_version": 1,
            "kind": "https-mtls",
            "descriptor": public_connection(self.descriptor),
        }

    def __init__(self, root: Path, *, descriptor: dict[str, Any] | None = None) -> None:
        self.root = root
        self.descriptor = (
            read_connection(root) if descriptor is None else dict(descriptor)
        )
        try:
            compute_transport.origin(self.descriptor)
        except ModelUnavailable:
            raise ValueError("ASC_TRAINING_REMOTE_DESCRIPTOR_INVALID") from None
        capabilities = self.request("GET", "/v1/training/capabilities")
        if (
            capabilities is None
            or capabilities.get("owner") != OWNER
            or capabilities.get("installation_id") != self.descriptor["installation_id"]
        ):
            raise ValueError("ASC_TRAINING_REMOTE_IDENTITY_INVALID")
        selected = capabilities.get("profile")
        if selected not in (PROFILE, CUDA_PROFILE):
            raise ValueError("ASC_TRAINING_REMOTE_PROFILE_UNAVAILABLE")
        self.selected_profile: TrainingProfile = (
            PROFILE if selected == PROFILE else CUDA_PROFILE
        )

    @property
    def profile(self) -> TrainingProfile:
        return self.selected_profile

    def request(
        self, method: str, path: str, value: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        payload = None if value is None else encoded(value)
        if payload is not None and len(payload) > MAX_PLAN_BYTES:
            raise ValueError("ASC_TRAINING_PLAN_TOO_LARGE")
        try:
            connection = compute_transport.connection(self.root, self.descriptor, 15)
        except ModelUnavailable:
            raise ValueError("ASC_TRAINING_REMOTE_CREDENTIALS_INVALID") from None
        try:
            connection.request(
                method,
                path,
                body=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Aelev-Installation": self.descriptor["installation_id"],
                },
            )
            response = connection.getresponse()
            raw = response.read(MAX_PLAN_BYTES + 1)
            if len(raw) > MAX_PLAN_BYTES:
                raise ValueError("ASC_TRAINING_REMOTE_RESULT_TOO_LARGE")
            result = object_value(json.loads(raw))
            if (
                response.status == 404
                and result.get("code") == "ASC_TRAINING_RESULT_PENDING"
            ):
                return None
            if response.status != 200:
                code = result.get("code")
                if (
                    not isinstance(code, str)
                    or re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None
                ):
                    code = "ASC_TRAINING_REMOTE_REQUEST_REJECTED"
                raise ValueError(code)
            return result
        except (OSError, http.client.HTTPException):
            raise OSError("ASC_TRAINING_REMOTE_UNAVAILABLE") from None
        finally:
            connection.close()

    def submit(self, plan: dict[str, Any]) -> str:
        validate_plan(plan, profile=self.profile)
        job_id, digest = identifier(plan["job_id"]), checksum(encoded(plan))
        result = self.request("POST", "/v1/training/plans/" + job_id, plan)
        if result != {"owner": OWNER, "job_id": job_id, "plan_digest": digest}:
            raise ValueError("ASC_TRAINING_REMOTE_RECEIPT_INVALID")
        return digest

    def result(self, job_id: str, plan_digest: str) -> dict[str, Any] | None:
        result = self.request("GET", "/v1/training/results/" + identifier(job_id))
        if result is not None:
            if (
                result.get("owner") != OWNER
                or result.get("job_id") != job_id
                or result.get("plan_digest") != plan_digest
            ):
                raise ValueError("ASC_TRAINING_BRIDGE_RESULT_MISMATCH")
            if (
                not isinstance(result.get("state"), str)
                or result["state"] not in NATIVE_STATES
            ):
                raise ComponentStateInvalid("ASC_TRAINING_COMPONENT_STATE_INVALID")
        return result

    def decide(self, job_id: str, plan_digest: str, action: str) -> None:
        value = {
            "owner": OWNER,
            "job_id": identifier(job_id),
            "plan_digest": plan_digest,
            "action": action,
        }
        if action not in {"COMMIT", "ROLLBACK"}:
            raise ValueError("ASC_TRAINING_COMPONENT_DECISION_INVALID")
        result = self.request("POST", "/v1/training/decisions/" + job_id, value)
        if result != value:
            raise ValueError("ASC_TRAINING_REMOTE_RECEIPT_INVALID")
