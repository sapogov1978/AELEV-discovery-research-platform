"""Digest-pinned owner decision; provider self-attestation never grants admission."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

OWNER = "deep-screening"
TASK = "SENSOR_SURFACE"
PREFIX = "DSS"
SCOPE_KEY = "instruction_digests"
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_BYTES = 65_536


class AdmissionError(RuntimeError):
    """A bounded owner-local admission rejection."""


@dataclass(frozen=True)
class Admission:
    admission_id: str
    digest: str
    image_digest: str
    release_digest: str
    scopes: tuple[str, ...]
    expires_at: datetime

    def require_scope(self, value: object) -> None:
        if not isinstance(value, str) or value not in self.scopes:
            raise AdmissionError(PREFIX + "_COMPUTE_ADMISSION_SCOPE_MISMATCH")


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("object required")
    return cast(dict[str, Any], value)


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("list required")
    return cast(list[object], value)


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone required")
    return result


def read(
    path: Path | None,
    expected_digest: str,
    image_digest: str,
    release_digest: str,
    *,
    now: datetime | None = None,
) -> Admission:
    if path is None or not expected_digest or not image_digest:
        raise AdmissionError(PREFIX + "_COMPUTE_ADMISSION_MISSING")
    try:
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid file")
        raw = path.read_bytes()
        if (
            len(raw) > MAX_BYTES
            or "sha256:" + hashlib.sha256(raw).hexdigest() != expected_digest
        ):
            raise ValueError("invalid digest")
        value = _object(json.loads(raw))
        fields = {
            "schema_version",
            "owner",
            "task",
            "status",
            "admission_id",
            "image_digest",
            "release_digest",
            "scope",
            "evidence",
            "approved_by",
            "approved_at",
            "expires_at",
        }
        if set(value) != fields:
            raise ValueError("invalid fields")
        if (
            type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or value["owner"] != OWNER
            or value["task"] != TASK
            or value["status"] != "QUALITY_ADMITTED"
            or not DIGEST.fullmatch(image_digest)
            or not DIGEST.fullmatch(release_digest)
            or value["image_digest"] != image_digest
            or value["release_digest"] != release_digest
        ):
            raise ValueError("invalid identity")
        for key in ("admission_id", "approved_by"):
            item = value[key]
            if (
                not isinstance(item, str)
                or re.fullmatch(r"[A-Za-z0-9._:@/-]{1,160}", item) is None
            ):
                raise ValueError("invalid decision identity")
        scope = _object(value["scope"])
        if set(scope) != {SCOPE_KEY}:
            raise ValueError("invalid scope")
        scopes = _list(scope[SCOPE_KEY])
        if (
            not 1 <= len(scopes) <= 64
            or any(
                not isinstance(item, str)
                or not 1 <= len(item) <= 240
                or any(ord(c) < 33 or ord(c) > 126 for c in item)
                or "*" in item
                for item in scopes
            )
            or len(set(scopes)) != len(scopes)
        ):
            raise ValueError("invalid scope")
        evidence = _object(value["evidence"])
        if set(evidence) != {"release", "quality", "deployment"} or any(
            not isinstance(item, str) or not DIGEST.fullmatch(item)
            for item in evidence.values()
        ):
            raise ValueError("invalid evidence")
        approved = _timestamp(value["approved_at"])
        expires = _timestamp(value["expires_at"])
        current = now or datetime.now(UTC)
        if expires <= approved:
            raise ValueError("invalid validity interval")
        if approved > current:
            raise AdmissionError(PREFIX + "_COMPUTE_ADMISSION_NOT_YET_VALID")
        if expires <= current:
            raise AdmissionError(PREFIX + "_COMPUTE_ADMISSION_EXPIRED")
        return Admission(
            value["admission_id"],
            expected_digest,
            image_digest,
            release_digest,
            tuple(cast(str, item) for item in scopes),
            expires,
        )
    except AdmissionError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise AdmissionError(PREFIX + "_COMPUTE_ADMISSION_INVALID") from None


def environment(release_digest: str) -> Admission:
    setting = "AELEV_" + PREFIX + "_"
    # Paths/digests are owned configuration; no provider credentials are read.
    path = os.environ.get(setting + "COMPUTE_ADMISSION_FILE", "").strip()
    return read(
        Path(path) if path else None,
        os.environ.get(setting + "COMPUTE_ADMISSION_DIGEST", "").strip(),
        os.environ.get(setting + "COMPUTE_IMAGE_DIGEST", "").strip(),
        release_digest,
    )
