"""Owner decisions are independent, exact, scoped, expiring and fail closed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from admission_fixtures import IMAGE, RELEASE, configure

from advance_screening import compute_admission as admission


def test_valid_owner_decision_binds_image_descriptor_and_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = configure(tmp_path, monkeypatch)
    record = admission.environment(RELEASE)
    assert record.image_digest == IMAGE
    assert record.release_digest == RELEASE
    record.require_scope(value["scope"][admission.SCOPE_KEY][0])
    with pytest.raises(admission.AdmissionError, match="SCOPE_MISMATCH"):
        record.require_scope("another-scope")


@pytest.mark.parametrize(
    "changes",
    [
        {"owner": "another-owner"},
        {"task": "another-task"},
        {"release_digest": "sha256:" + "e" * 64},
        {"image_digest": "sha256:" + "e" * 64},
        {"status": "READY"},
        {"schema_version": True},
        {"scope": {admission.SCOPE_KEY: ["*"]}},
        {"scope": {admission.SCOPE_KEY: []}},
        {"scope": {admission.SCOPE_KEY: ["repeated", "repeated"]}},
        {"evidence": {"quality": "sha256:" + "d" * 64}},
        {"model": "not-owner-configuration"},
        {"approved_at": "2026-11-11T01:00:00"},
    ],
)
def test_invalid_decision_never_grants_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
) -> None:
    configure(tmp_path, monkeypatch, changes=changes)
    with pytest.raises(admission.AdmissionError, match="ADMISSION_INVALID"):
        admission.environment(RELEASE)


def test_expiry_future_decision_and_missing_file_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    configure(
        tmp_path,
        monkeypatch,
        changes={
            "approved_at": (now - timedelta(hours=2)).isoformat(),
            "expires_at": (now - timedelta(hours=1)).isoformat(),
        },
    )
    with pytest.raises(admission.AdmissionError, match="ADMISSION_EXPIRED"):
        admission.environment(RELEASE)
    configure(
        tmp_path,
        monkeypatch,
        changes={
            "approved_at": (now + timedelta(hours=1)).isoformat(),
            "expires_at": (now + timedelta(hours=2)).isoformat(),
        },
    )
    with pytest.raises(admission.AdmissionError, match="NOT_YET_VALID"):
        admission.environment(RELEASE)
    (tmp_path / "owner-admission.json").unlink()
    with pytest.raises(admission.AdmissionError, match="ADMISSION_INVALID"):
        admission.environment(RELEASE)


def test_changed_decision_is_not_accepted_under_previous_pin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    admission.environment(RELEASE)
    path = tmp_path / "owner-admission.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(admission.AdmissionError, match="ADMISSION_INVALID"):
        admission.environment(RELEASE)
