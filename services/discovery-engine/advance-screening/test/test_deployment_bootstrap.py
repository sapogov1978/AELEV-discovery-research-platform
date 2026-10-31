"""First transfer stops only training writers until the new model is ready."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_installation_activation import fixture as activation_fixture
from test_installation_deployment import fixture as deployment_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture
from test_model_bootstrap import evidence

from advance_screening import installation_deployment as deployment

_REGISTERED = (activation_fixture, lifecycle_fixture)
fixture = deployment_fixture


@pytest.fixture
def bootstrap(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    fixture["seed"]["plan"]["compute"]["backend"] = "metal"
    before = fixture["docker"].inspect.side_effect

    def inspect(kind: str, name: str) -> Any:
        result = before(kind, name)
        if kind == "image" and result is not None:
            result["Config"]["Labels"]["io.aelev.asc.model-bootstrap"] = "1"
        return result

    fixture["docker"].inspect.side_effect = inspect
    normal = fixture["docker"].runtime_oneshot.side_effect

    def response(*args: Any, **kwargs: Any) -> bytes:
        payload = json.loads(args[3])
        if payload["stage"] != "bootstrap":
            return normal(*args, **kwargs)
        fixture["workflow_events"].append("bootstrap")
        return json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": fixture["docker"].installation_id,
                "code": "ASC_INSTALL_MODEL_BOOTSTRAP_TRANSPORT_VERIFIED",
                "source": payload["source"],
                "target": {"observed_at": datetime.now(UTC).isoformat()},
                "observed_at": datetime.now(UTC).isoformat(),
                "bundle_digest": "sha256:" + "f" * 64,
                "runtime_ready": False,
                "inference_requested": False,
                "queue_resumed": False,
            }
        ).encode()

    fixture["docker"].runtime_oneshot.side_effect = response
    partial = Mock(
        return_value={
            "code": "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED",
            "stopped": {"api": "a" * 64, "trainer": "b" * 64},
        }
    )
    monkeypatch.setattr(deployment.handover, "stop_training_writers", partial)

    def completed(*_args: Any) -> dict[str, Any]:
        return copy.deepcopy(partial.return_value)

    monkeypatch.setattr(
        deployment.handover, "training_writers_completed", Mock(side_effect=completed)
    )
    return {**fixture, "partial": partial, "bootstrap": evidence()}


def run(data: dict[str, Any], action: str, *, receipt: bool = False) -> dict[str, Any]:
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "deployment": data["seed"],
        "action": "deployment-" + action,
    }
    if action in {"bootstrap-prepare", "bootstrap-writers"}:
        value["bootstrap"] = data["bootstrap"]
    if receipt:
        value["receipt"] = data["source"]
    return deployment.run(value, data["docker"], "test-engine", data["root"])


def prepare(data: dict[str, Any]) -> None:
    assert (
        run(data, "bootstrap-configuration")["code"]
        == "ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_CONFIGURATION_PREPARED"
    )
    assert (
        run(data, "bootstrap-prepare")["code"]
        == "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED"
    )


def test_archive_preparation_has_no_authority_to_stop_or_suspend(
    bootstrap: dict[str, Any],
) -> None:
    answer = run(bootstrap, "bootstrap-configuration")
    assert "request" not in answer
    assert bootstrap["workflow_events"] == ["discover", "prepare", "capture"]
    bootstrap["partial"].assert_not_called()
    bootstrap["handover"].assert_not_called()
    assert run(bootstrap, "bootstrap-configuration") == answer
    assert bootstrap["workflow_events"].count("prepare") == 1


def test_partial_handover_then_fresh_ready_gate_reuses_original_receipt(
    bootstrap: dict[str, Any],
) -> None:
    prepare(bootstrap)
    result = run(bootstrap, "bootstrap-writers", receipt=True)
    assert result["code"] == "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED"
    assert result["installation_ready"] is result["queue_resumed"] is False
    bootstrap["partial"].assert_called_once()
    assert bootstrap["partial"].call_args.kwargs["quiescence"] is not None
    bootstrap["handover"].assert_not_called()
    count = bootstrap["workflow_events"].count("bootstrap")
    assert run(bootstrap, "bootstrap-writers", receipt=True) == result
    assert bootstrap["workflow_events"].count("bootstrap") == count
    ready = run(bootstrap, "prepare")
    assert ready["code"] == "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED"
    assert ready["receipt"] == bootstrap["source"] and "request" not in ready
    assert (
        run(bootstrap, "quiesce", receipt=True)["code"]
        == "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED"
    )
    bootstrap["handover"].assert_called_once()
    bootstrap["partial"].assert_called_once()


def test_new_model_unavailable_never_stops_remaining_roles(
    bootstrap: dict[str, Any],
) -> None:
    prepare(bootstrap)
    run(bootstrap, "bootstrap-writers", receipt=True)
    bootstrap["docker"].runtime_oneshot.side_effect = ValueError(
        "ASC_INSTALL_MODEL_HOST_NOT_READY"
    )
    with pytest.raises(ValueError, match="HOST_NOT_READY"):
        run(bootstrap, "prepare")
    with pytest.raises(ValueError, match="HOST_NOT_READY"):
        run(bootstrap, "quiesce", receipt=True)
    bootstrap["handover"].assert_not_called()
    bootstrap["snapshot"].assert_not_called()


@pytest.mark.parametrize("bad", ["stale", "run", "config", "receipt", "tls"])
def test_changed_source_or_proof_never_stops_writers(
    bootstrap: dict[str, Any], bad: str
) -> None:
    prepare(bootstrap)
    if bad == "stale":
        bootstrap["bootstrap"]["observed_at"] = "2000-01-01T00:00:00+00:00"
    elif bad == "run":
        bootstrap["bootstrap"]["run_id"] = str(uuid4())
    elif bad == "config":
        bootstrap["bootstrap"]["target_config_sha256"] = "f" * 64
    elif bad == "receipt":
        next(iter(bootstrap["source"]["targets"].values()))["expected"]["id"] = "e" * 64
    else:
        bootstrap["docker"].runtime_oneshot.side_effect = ValueError(
            "ASC_QWEN_REMOTE_TLS_REJECTED"
        )
    with pytest.raises(ValueError):
        run(bootstrap, "bootstrap-writers", receipt=True)
    bootstrap["partial"].assert_not_called()
    bootstrap["handover"].assert_not_called()


def test_lost_writer_reply_resumes_same_stop_not_new_discovery(
    bootstrap: dict[str, Any],
) -> None:
    prepare(bootstrap)
    bootstrap["partial"].side_effect = ValueError("ASC_INSTALL_DOCKER_DEADLINE")
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(bootstrap, "bootstrap-writers", receipt=True)
    bootstrap["partial"].side_effect = None
    result = run(bootstrap, "bootstrap-writers", receipt=True)
    assert result["code"] == "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED"
    assert (
        bootstrap["workflow_events"].count("discover")
        == bootstrap["workflow_events"].count("prepare")
        == 1
    )
    first, second = bootstrap["partial"].call_args_list
    assert first.args == second.args
    bootstrap["handover"].assert_not_called()
