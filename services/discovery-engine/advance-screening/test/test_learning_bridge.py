"""Native receipts cannot name coordinator-owned terminal phases."""

import uuid
from pathlib import Path

import pytest

from advance_screening.learning_bridge import ComponentStateInvalid, LearningBridge
from advance_screening.training_protocol import NATIVE_STATES, OWNER, write


@pytest.mark.parametrize("phase", ["DONE", "RECHECK", "SUBMITTED", None])
def test_native_receipt_cannot_release_hold_with_a_coordinator_phase(
    tmp_path: Path, phase: str | None
) -> None:
    for name in ("requests", "results"):
        (tmp_path / name).mkdir()
        write(tmp_path / name / "owner.json", {"owner": OWNER})
    job_id = str(uuid.uuid4())
    plan_digest = "sha256:" + "a" * 64
    value = {
        "owner": OWNER,
        "job_id": job_id,
        "plan_digest": plan_digest,
        "state": phase,
    }
    path = tmp_path / "results" / (job_id + ".json")
    write(path, value)
    bridge = LearningBridge(tmp_path / "requests", tmp_path / "results")
    with pytest.raises(ComponentStateInvalid, match="COMPONENT_STATE_INVALID"):
        bridge.result(job_id, plan_digest)
    for allowed in sorted(NATIVE_STATES):
        write(path, {**value, "state": allowed})
        assert bridge.result(job_id, plan_digest) == {**value, "state": allowed}
