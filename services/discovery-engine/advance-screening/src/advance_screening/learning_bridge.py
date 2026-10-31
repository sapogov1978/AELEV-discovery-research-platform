"""Two one-way directories owned by this service, never a host command channel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .training_protocol import (
    NATIVE_STATES,
    OWNER,
    PROFILE,
    TrainingProfile,
    checksum,
    encoded,
    identifier,
    read,
    write,
)


class ComponentStateInvalid(ValueError):
    pass


class LearningBridge:
    @property
    def binding(self) -> dict[str, Any]:
        return {
            "owner": OWNER,
            "schema_version": 1,
            "kind": "local",
            "requests": str(self.requests),
            "results": str(self.results),
        }

    @property
    def profile(self) -> TrainingProfile:
        return PROFILE

    def __init__(self, requests: Path, results: Path) -> None:
        self.requests, self.results = requests, results
        for root in (requests, results):
            if (
                root.is_symlink()
                or not root.is_dir()
                or read(root / "owner.json").get("owner") != OWNER
            ):
                raise ValueError("ASC_TRAINING_BRIDGE_NOT_CONFIGURED")

    def submit(self, plan: dict[str, Any]) -> str:
        job_id = identifier(plan["job_id"])
        write(self.requests / (job_id + ".json"), plan, immutable=True)
        return checksum(encoded(plan))

    def result(self, job_id: str, plan_digest: str) -> dict[str, Any] | None:
        path = self.results / (identifier(job_id) + ".json")
        if not path.exists():
            return None
        value = read(path)
        if (
            value.get("owner") != OWNER
            or value.get("job_id") != job_id
            or value.get("plan_digest") != plan_digest
        ):
            raise ValueError("ASC_TRAINING_BRIDGE_RESULT_MISMATCH")
        if (
            not isinstance(value.get("state"), str)
            or value["state"] not in NATIVE_STATES
        ):
            raise ComponentStateInvalid("ASC_TRAINING_COMPONENT_STATE_INVALID")
        return value

    def decide(self, job_id: str, plan_digest: str, action: str) -> None:
        if action not in {"COMMIT", "ROLLBACK"}:
            raise ValueError("ASC_TRAINING_COMPONENT_DECISION_INVALID")
        write(
            self.requests / (identifier(job_id) + "." + action.lower() + ".json"),
            {
                "owner": OWNER,
                "job_id": job_id,
                "plan_digest": plan_digest,
                "action": action,
            },
            immutable=True,
        )
