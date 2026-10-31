"""Persistent remote intents; all labels and artifacts are software fixtures."""

from __future__ import annotations

import copy
import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest

from advance_screening.compute_learning import TrainingInbox
from advance_screening.training_protocol import (
    CUDA_PROFILE,
    OWNER,
    checksum,
    encoded,
    read,
    write,
)


def plan(*, confirmed: bool = False) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for split in ("TRAIN", "VALIDATION", "HOLDOUT"):
        for label in ("SUBJECT_MATCH", "SUBJECT_MISMATCH"):
            identity = hashlib.sha256((split + label).encode()).hexdigest()
            records.append(
                {
                    "label_owner": OWNER,
                    "decision_id": identity,
                    "site_id": identity,
                    "source_family_id": identity,
                    "label": label,
                    "split": split,
                    "profile_ref": "sha256:" + "e" * 64,
                    "language": "en",
                    "messages": [
                        {"role": "system", "content": "Synthetic instruction"},
                        {"role": "user", "content": "Synthetic material"},
                    ],
                }
            )
    return {
        "owner": OWNER,
        "schema_version": 1,
        "job_id": str(uuid.uuid4()),
        "profile": copy.deepcopy(CUDA_PROFILE),
        "records": records,
        "baseline_release": {
            "sampling": {"max_tokens": 32},
            "model_sha256": "b" * 64,
            "engine_sha256": "c" * 64,
        },
        "validation_confirmed": confirmed,
    }


def inbox(root: Path) -> TrainingInbox:
    for name in ("requests", "results"):
        directory = root / "learning" / name
        directory.mkdir(parents=True, exist_ok=True)
        write(directory / "owner.json", {"owner": OWNER}, immutable=True)
    return TrainingInbox(root, CUDA_PROFILE)


def test_lost_submit_receipt_is_recoverable_and_does_not_duplicate(
    tmp_path: Path,
) -> None:
    store, request = inbox(tmp_path), plan()
    first = store.submit(request["job_id"], request)
    assert inbox(tmp_path).submit(request["job_id"], request) == first
    assert first["plan_digest"] == checksum(encoded(request))
    assert len(list((tmp_path / "learning/requests").glob("*.json"))) == 2
    changed = copy.deepcopy(request)
    changed["validation_confirmed"] = True
    with pytest.raises(ValueError, match="COLLISION"):
        store.submit(changed["job_id"], changed)
    assert (
        read(tmp_path / "learning/requests" / (request["job_id"] + ".json")) == request
    )


def test_unknown_or_overlapping_plan_is_not_accepted(tmp_path: Path) -> None:
    store, first, second = inbox(tmp_path), plan(), plan()
    store.submit(first["job_id"], first)
    with pytest.raises(ValueError, match="INBOX_BUSY"):
        store.submit(second["job_id"], second)
    second["profile"]["rank"] = 4096
    with pytest.raises(ValueError, match="PLAN_INVALID"):
        store.submit(second["job_id"], second)


def test_rollback_before_lost_submission_is_a_persistent_tombstone(
    tmp_path: Path,
) -> None:
    store, request = inbox(tmp_path), plan()
    command = {
        "owner": OWNER,
        "job_id": request["job_id"],
        "plan_digest": checksum(encoded(request)),
        "action": "ROLLBACK",
    }
    store.decide(request["job_id"], command)
    inbox(tmp_path).submit(request["job_id"], request)
    assert not (tmp_path / "learning/requests" / (request["job_id"] + ".json")).exists()
    result = store.result(request["job_id"])
    assert result is not None
    assert result["baseline_restored"] is True
    assert result["state"] == "ROLLED_BACK"


def test_commit_needs_exact_plan_preparation_and_explicit_validation(
    tmp_path: Path,
) -> None:
    store, request = inbox(tmp_path), plan()
    receipt = store.submit(request["job_id"], request)
    command = {**receipt, "action": "COMMIT"}
    with pytest.raises(ValueError, match="VALIDATION_NOT_CONFIRMED"):
        store.decide(request["job_id"], command)
    request2 = plan(confirmed=True)
    store2 = inbox(tmp_path / "second")
    receipt2 = store2.submit(request2["job_id"], request2)
    with pytest.raises(ValueError, match="COMMIT_NOT_PREPARED"):
        store2.decide(request2["job_id"], {**receipt2, "action": "COMMIT"})
    write(
        tmp_path / "second/learning/results" / (request2["job_id"] + ".json"),
        {**receipt2, "state": "PREPARED"},
    )
    assert (
        store2.decide(request2["job_id"], {**receipt2, "action": "COMMIT"})["action"]
        == "COMMIT"
    )
