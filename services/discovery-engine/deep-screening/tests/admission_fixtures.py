"""Synthetic owner decisions for admission contract tests only."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from deep_screening import compute_admission as admission
from deep_screening.research import INSTRUCTION_DIGEST

RELEASE = "sha256:" + "a" * 64
IMAGE = "sha256:" + "b" * 64


def configure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    release: str = RELEASE,
    scopes: tuple[str, ...] | None = None,
    changes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    value: dict[str, Any] = {
        "schema_version": 1,
        "owner": admission.OWNER,
        "task": admission.TASK,
        "status": "QUALITY_ADMITTED",
        "admission_id": "synthetic-test-decision",
        "image_digest": IMAGE,
        "release_digest": release,
        "scope": {admission.SCOPE_KEY: list(scopes or (INSTRUCTION_DIGEST,))},
        "evidence": {
            key: "sha256:" + "d" * 64 for key in ("release", "quality", "deployment")
        },
        "approved_by": "synthetic-test-operator",
        "approved_at": (now - timedelta(hours=1)).isoformat(),
        "expires_at": (now + timedelta(hours=1)).isoformat(),
    }
    value.update(changes or {})
    raw = json.dumps(value, sort_keys=True).encode()
    path = tmp_path / "owner-admission.json"
    path.write_bytes(raw)
    prefix = "AELEV_" + admission.PREFIX + "_"
    monkeypatch.setenv(prefix + "COMPUTE_ADMISSION_FILE", str(path))
    monkeypatch.setenv(
        prefix + "COMPUTE_ADMISSION_DIGEST", "sha256:" + hashlib.sha256(raw).hexdigest()
    )
    monkeypatch.setenv(prefix + "COMPUTE_IMAGE_DIGEST", IMAGE)
    return value
