"""One original plan drives preparation/quiescence without manual inventory."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_activation import fixture as activation_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture

from advance_screening import installation_activation as activation
from advance_screening import installation_deployment as deployment
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import control_descriptor, parameters

_REGISTERED = activation_fixture
_LIFECYCLE_REGISTERED = lifecycle_fixture


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("activation_fixture")
    preparation = data["document"]["preparation"]
    seed = {k: v for k, v in preparation.items() if k != "inventory"}
    source = data["document"]["snapshot"]["handover"]["recovery"]
    captured = {
        "schema_version": 1,
        "daemon_id": "test-engine",
        "action": "status",
        "targets": [
            {"name": name, "expected": row["expected"]}
            for name, row in sorted(source["targets"].items())
        ],
    }
    events: list[str] = []

    def workflow(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("prepare")
        return {"prepared": True}

    def discover(_docker: Any) -> dict[str, Any]:
        events.append("discover")
        return copy.deepcopy(preparation["inventory"])

    def capture(_docker: Any, _inventory: Any) -> dict[str, Any]:
        events.append("capture")
        return copy.deepcopy(captured)

    def readiness(*_args: Any, **_kwargs: Any) -> bytes:
        assert json.loads(_args[3])["scope"] == "control"
        events.append("model")
        return json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": data["docker"].installation_id,
                "code": "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED",
                "stage": "running",
                "observed_at": datetime.now(UTC).isoformat(),
                "inference_requested": False,
                "model_connection_verified": False,
                "queue_resumed": False,
                "bundle_digest": "sha256:" + "f" * 64,
                "model_sha256": control_descriptor(
                    parameters(Plan.model_validate(preparation["plan"]))
                )["model_digest"],
                "engine_sha256": "test-engine",
                "adapter_sha256": None,
            }
        ).encode()

    monkeypatch.setattr(deployment.workflow, "run", Mock(side_effect=workflow))
    monkeypatch.setattr(deployment, "discover", Mock(side_effect=discover))
    monkeypatch.setattr(deployment.recovery, "capture", Mock(side_effect=capture))
    data["docker"].runtime_oneshot.side_effect = readiness
    stop = Mock(return_value={"stopped": True})
    monkeypatch.setattr(deployment.handover, "run", stop)
    return {
        **data,
        "seed": seed,
        "source": source,
        "captured": captured,
        "workflow_events": events,
        "handover": stop,
    }


def run(
    fixture: dict[str, Any], receipt: dict[str, Any] | None = None
) -> dict[str, Any]:
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "deployment": fixture["seed"],
        "action": "deployment-prepare" if receipt is None else "deployment-quiesce",
    }
    if receipt is not None:
        value["receipt"] = receipt
    return deployment.run(value, fixture["docker"], "test-engine", fixture["root"])


def test_plan_discovers_once_then_drives_frozen_handover_and_snapshot(
    fixture: dict[str, Any],
) -> None:
    prepared = run(fixture)
    assert prepared["code"] == "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED"
    assert prepared["request"] == {**fixture["captured"], "action": "suspend"}
    assert fixture["workflow_events"] == [
        "discover",
        "prepare",
        "model",
        "capture",
        "model",
    ]
    answer = run(fixture, fixture["source"])
    assert answer["code"] == "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED"
    assert answer["activation"] == fixture["document"]
    assert fixture["handover"].call_count == fixture["snapshot"].call_count == 1
    count = len(fixture["workflow_events"])
    assert run(fixture) == answer and run(fixture, fixture["source"]) == answer
    assert len(fixture["workflow_events"]) == count
    assert fixture["handover"].call_count == fixture["snapshot"].call_count == 1
    assert answer["installation_ready"] is False and answer["queue_resumed"] is False


def test_result_runs_through_existing_activation_without_another_stop(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    answer = run(fixture, fixture["source"])
    result = activation.run(
        answer["activation"], fixture["docker"], "test-engine", fixture["root"]
    )
    assert result["runtime_started"] is True and result["recovery_transferred"] is False
    assert len(fixture["events"]) == 27 and fixture["handover"].call_count == 1


def test_control_schema_not_ready_never_freezes_authority_to_suspend(
    fixture: dict[str, Any],
) -> None:
    fixture["docker"].runtime_oneshot.side_effect = ValueError(
        "ASC_INSTALL_RUNTIME_PROBE_SCHEMA_CHANGED"
    )
    with pytest.raises(ValueError, match="SCHEMA_CHANGED"):
        run(fixture)
    assert not fixture["handover"].called
    assert not list(fixture["root"].glob("control-deployments/*/selection.json"))
    assert not fixture["events"]


def test_suspended_request_cannot_substitute_another_fingerprint(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    receipt = copy.deepcopy(fixture["source"])
    next(iter(receipt["targets"].values()))["expected"]["config_hash"] = "a" * 64
    with pytest.raises(ValueError, match="SUSPEND_RECEIPT_CHANGED"):
        run(fixture, receipt)
    assert not fixture["handover"].called and not fixture["snapshot"].called


@pytest.mark.parametrize("phase", ["stop", "snapshot"])
def test_lost_child_observation_retains_same_request_without_new_discovery(
    fixture: dict[str, Any],
    phase: str,
) -> None:
    run(fixture)
    child = fixture["handover"] if phase == "stop" else fixture["snapshot"]
    previous = child.return_value
    child.side_effect = ValueError("ASC_INSTALL_DOCKER_DEADLINE")
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture, fixture["source"])
    assert not list(fixture["root"].glob("control-deployments/*/quiesced.json"))
    child.side_effect = None
    child.return_value = previous
    assert (
        run(fixture, fixture["source"])["code"]
        == "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED"
    )
    assert fixture["workflow_events"].count("discover") == 1
    assert fixture["workflow_events"].count("prepare") == 1


def test_late_configuration_drift_never_emits_activation(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    original = fixture["configuration"].return_value
    fixture["configuration"].side_effect = [original, {**original, "drift": True}]
    with pytest.raises(ValueError, match="CONFIGURATION_CHANGED"):
        run(fixture, fixture["source"])
    assert not list(fixture["root"].glob("control-deployments/*/quiesced.json"))


def test_quiesce_without_preparation_never_stops(fixture: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="NOT_PREPARED"):
        run(fixture, fixture["source"])
    assert not fixture["handover"].called and not fixture["events"]


@pytest.mark.parametrize(
    "bad",
    [
        "wrong-worker",
        "clock",
        "inference",
        "queue",
        "bundle",
        "model",
        "engine",
        "adapter",
    ],
)
def test_initial_rpc_must_be_fresh_exact_and_nonmutating(
    fixture: dict[str, Any], bad: str
) -> None:
    run(fixture)
    before = fixture["docker"].runtime_oneshot.side_effect

    def changed(*args: Any, **kwargs: Any) -> bytes:
        result = json.loads(before(*args, **kwargs))
        field = {
            "wrong-worker": "installation_id",
            "clock": "observed_at",
            "inference": "inference_requested",
            "queue": "queue_resumed",
            "bundle": "bundle_digest",
            "model": "model_sha256",
            "engine": "engine_sha256",
            "adapter": "adapter_sha256",
        }[bad]
        result[field] = (
            123
            if bad in {"engine", "adapter"}
            else (
                True
                if bad in {"inference", "queue"}
                else "2000-01-01T00:00:00+00:00" if bad == "clock" else "different"
            )
        )
        return json.dumps(result).encode()

    fixture["docker"].runtime_oneshot.side_effect = changed
    with pytest.raises(ValueError, match="PREFLIGHT_INVALID"):
        run(fixture)
    assert not fixture["handover"].called
