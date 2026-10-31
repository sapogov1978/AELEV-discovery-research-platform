"""Durable bounded training inbox on this installation's compute node."""

from __future__ import annotations

import contextlib
import fcntl
import re
from collections.abc import Generator
from pathlib import Path
from typing import Any

from .training_protocol import (
    OWNER,
    TrainingProfile,
    checksum,
    encoded,
    identifier,
    read,
    validate_plan,
    write,
)


class TrainingInbox:
    def __init__(self, root: Path, profile: TrainingProfile) -> None:
        self.root, self.profile = root, profile
        for name in ("requests", "results"):
            path = root / "learning" / name
            if (
                path.is_symlink()
                or not path.is_dir()
                or read(path / "owner.json").get("owner") != OWNER
            ):
                raise ValueError("ASC_TRAINING_INBOX_NOT_CONFIGURED")

    def submit(self, job_id: str, value: dict[str, Any]) -> dict[str, Any]:
        job_id = identifier(job_id)
        plan = validate_plan(value, profile=self.profile)
        if plan["job_id"] != job_id:
            raise ValueError("ASC_TRAINING_JOB_ID_MISMATCH")
        digest = checksum(encoded(plan))
        requests = self.root / "learning/requests"
        with self.lock():
            path = requests / (job_id + ".json")
            if path.exists():
                write(path, plan, immutable=True)
            else:
                # One uncompleted operation owns this accelerator. The same
                # durable intent may be retried, never a new overlapping plan.
                for other in requests.glob("*.json"):
                    try:
                        other_id = identifier(other.stem)
                    except ValueError:
                        continue
                    result = self.root / "learning/results" / (other_id + ".json")
                    if not result.exists() or read(result).get("state") not in {
                        "COMMITTED",
                        "ROLLED_BACK",
                        "FAILED",
                    }:
                        raise ValueError("ASC_TRAINING_INBOX_BUSY")
                # A lost-submit compensation is a durable tombstone; a late
                # submit cannot resurrect cancelled work.
                rollback = requests / (job_id + ".rollback.json")
                if rollback.exists():
                    expected = {
                        "owner": OWNER,
                        "job_id": job_id,
                        "plan_digest": digest,
                        "action": "ROLLBACK",
                    }
                    if read(rollback) != expected:
                        raise ValueError("ASC_TRAINING_COMPONENT_COLLISION")
                else:
                    write(path, plan, immutable=True)
        return {"owner": OWNER, "job_id": job_id, "plan_digest": digest}

    def result(self, job_id: str) -> dict[str, Any] | None:
        path = self.root / "learning/results" / (identifier(job_id) + ".json")
        return read(path) if path.exists() else None

    def decide(self, job_id: str, value: dict[str, Any]) -> dict[str, Any]:
        job_id = identifier(job_id)
        action, digest = value.get("action"), value.get("plan_digest")
        if (
            set(value) != {"owner", "job_id", "plan_digest", "action"}
            or value.get("owner") != OWNER
            or value.get("job_id") != job_id
            or action not in {"COMMIT", "ROLLBACK"}
            or not isinstance(digest, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None
        ):
            raise ValueError("ASC_TRAINING_COMPONENT_DECISION_INVALID")
        requests = self.root / "learning/requests"
        with self.lock():
            path = requests / (job_id + ".json")
            if path.exists():
                if checksum(encoded(read(path))) != digest:
                    raise ValueError("ASC_TRAINING_COMPONENT_COLLISION")
                if action == "COMMIT":
                    if read(path).get("validation_confirmed") is not True:
                        raise ValueError("ASC_TRAINING_VALIDATION_NOT_CONFIRMED")
                    result = self.result(job_id)
                    if result is None or result.get("state") not in {
                        "PREPARED",
                        "COMMITTED",
                    }:
                        raise ValueError("ASC_TRAINING_COMMIT_NOT_PREPARED")
            elif action != "ROLLBACK":
                raise ValueError("ASC_TRAINING_PLAN_NOT_FOUND")
            write(
                requests / (job_id + "." + action.lower() + ".json"),
                value,
                immutable=True,
            )
            if not path.exists():
                write(
                    self.root / "learning/results" / (job_id + ".json"),
                    {
                        "owner": OWNER,
                        "job_id": job_id,
                        "plan_digest": digest,
                        "state": "ROLLED_BACK",
                        "baseline_restored": True,
                        "reason": "ASC_TRAINING_CANCELLED_BEFORE_SUBMISSION",
                    },
                    immutable=True,
                )
        return {
            "owner": OWNER,
            "job_id": job_id,
            "plan_digest": digest,
            "action": action,
        }

    @contextlib.contextmanager
    def lock(self) -> Generator[None]:
        """Serialize durable inbox mutations, not the multi-hour computation."""
        path = self.root / "learning/inbox.lock"
        if path.is_symlink():
            raise ValueError("ASC_TRAINING_INBOX_LOCK_INVALID")
        with path.open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield
