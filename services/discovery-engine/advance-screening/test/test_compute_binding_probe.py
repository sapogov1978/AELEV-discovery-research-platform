"""A transport observation cannot grant model admission or change placement."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan

from advance_screening import installation_compute_binding_probe as binding
from advance_screening.events import digest, encode
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import control_descriptor, parameters
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen import verify_host_status
from advance_screening.qwen_release import release


@pytest.fixture
def candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Plan, bytes, dict[str, Any], Mock]:
    plan = Plan.model_validate(public_plan())
    lock = json.loads((Path(__file__).parents[1] / "model-lock.json").read_bytes())
    raw = encode(
        release(
            lock,
            {
                "owner": "advance-screening",
                "model_digest": lock["models"][0]["sha256"],
                "binary_digest": "fixture-engine",
            },
        )
    )
    status: dict[str, Any] = {
        "owner": "advance-screening",
        "installation_id": plan.installation_id,
        "model_digest": lock["models"][0]["sha256"],
        "engine_digest": "fixture-engine",
        "state": "BLOCKED_MEMORY",
        "reason": "HOST_MEMORY_BUDGET_UNAVAILABLE",
        "run_id": str(uuid.uuid4()),
        "supervisor_pid": 17,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    client = Mock()
    client.request.return_value = status
    factory = Mock(return_value=client)
    monkeypatch.setattr(binding, "ModelClient", factory)
    return plan, raw, status, factory


@pytest.mark.parametrize("state", ["READY", "STARTING", "BLOCKED_MEMORY", "FAILED"])
def test_verification_never_infers_applies_or_admits(
    candidate: Any, tmp_path: Path, state: str
) -> None:
    plan, raw, status, factory = candidate
    status["state"] = state
    report = binding.probe(plan, tmp_path, raw, digest(raw))
    assert report["runtime_state"] == state
    assert report["runtime_observed_at"] == status["updated_at"]
    assert report["model_ready"] is False
    assert report["binding_applied"] is False
    assert report["inference_requested"] is False
    assert report["queue_resumed"] is False
    factory.assert_called_once_with(
        tmp_path,
        status["model_digest"],
        descriptor=control_descriptor(parameters(plan)),
    )
    factory.return_value.request.assert_called_once_with("/v1/runtime/status")
    assert not list(tmp_path.iterdir())
    if state != "READY":
        with pytest.raises(ModelUnavailable):
            verify_host_status(
                tmp_path, status["model_digest"], "fixture-engine", observation=status
            )


@pytest.mark.parametrize(
    "change",
    [
        {"installation_id": "foreign"},
        {"owner": "foreign"},
        {"model_digest": "foreign"},
        {"engine_digest": "foreign"},
        {"adapter_digest": "foreign"},
        {"state": "STOPPED"},
        {"state": "TRAINING"},
        {"state": []},
        {"run_id": str(uuid.UUID(int=0))},
        {"run_id": "wrong"},
        {"supervisor_pid": True},
        {"supervisor_pid": 0},
        {"updated_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()},
        {"updated_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
    ],
)
def test_mismatch_or_stale_observation_cannot_verify(
    candidate: Any, tmp_path: Path, change: dict[str, Any]
) -> None:
    plan, raw, status, _ = candidate
    status.update(change)
    with pytest.raises((ModelUnavailable, ValueError)):
        binding.probe(plan, tmp_path, raw, digest(raw))
    assert not list(tmp_path.iterdir())


def test_unknown_reason_is_not_echoed(candidate: Any, tmp_path: Path) -> None:
    plan, raw, status, _ = candidate
    status["reason"] = {"secret": "synthetic-private"}
    report = binding.probe(plan, tmp_path, raw, digest(raw))
    assert report["runtime_reason"] is None
    assert "synthetic-private" not in json.dumps(report)


def test_release_digest_checked_before_network(candidate: Any, tmp_path: Path) -> None:
    plan, raw, _, factory = candidate
    with pytest.raises(ModelUnavailable, match="DIGEST_MISMATCH"):
        binding.probe(plan, tmp_path, raw, "0" * 64)
    factory.assert_not_called()
