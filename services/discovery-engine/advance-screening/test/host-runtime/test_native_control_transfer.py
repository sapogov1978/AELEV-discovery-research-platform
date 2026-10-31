"""Control activation keeps its own barriers without waiting for inference."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_control_recovery import INSTALLATION, PROJECT, PROVIDER, fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_control as control  # noqa: E402
import asc_host_model_wait as waiting  # noqa: E402

_REGISTERED = fixture


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("model_ready", [False, True])
def test_native_order_and_control_gate_without_second_suspend(
    fixture: dict[str, Any],
    resumed: bool,
    ready: bool,
    model_ready: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor, client = fixture["actor"], fixture["client"]
    events: list[str] = []
    observed = {"source": "bounded-fixture"}
    native_root = fixture["root"] / "model"
    monkeypatch.setattr(
        control.native_preparation,
        "ensure",
        Mock(side_effect=lambda *_args, **_kw: events.append("native-preparation")),
    )
    preflight = Mock(side_effect=lambda *_args: events.append("native-preflight"))
    monkeypatch.setattr(control.model_transfer, "preflight", preflight)
    monkeypatch.setattr(
        control.model_transfer, "source", lambda _root: observed if resumed else None
    )
    monkeypatch.setattr(
        control.model_observation, "observe", Mock(return_value=observed)
    )
    model = Mock(side_effect=lambda *_args: events.append("model-transfer"))
    monkeypatch.setattr(control.model_transfer, "transfer", model)

    wait = Mock(
        side_effect=(
            None if model_ready else ValueError("ASC_INSTALL_MODEL_WAIT_EXPIRED")
        )
    )
    monkeypatch.setattr(waiting, "until_ready", wait)
    handoff = Mock(
        return_value={
            "installation_ready": False,
            "model_connection_verified": False,
            "queue_resumed": False,
        }
    )
    monkeypatch.setattr(actor, "handoff", handoff)
    suspend = Mock(return_value={"same-receipt": True})
    monkeypatch.setattr(actor, "suspend", suspend)
    monkeypatch.setattr(
        control.egress_task,
        "hold",
        Mock(
            side_effect=lambda *_args: (
                events.append("egress-held") or {"timer_held": True}
            )
        ),
    )

    def stage(value: dict[str, Any]) -> dict[str, Any]:
        action = value["action"]
        events.append(action)
        if action == "deployment-bootstrap-configuration":
            return {"code": "ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_CONFIGURATION_PREPARED"}
        if action == "deployment-bootstrap-prepare" and not resumed:
            assert value["bootstrap"] == observed
            return {"code": "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED"}
        if action in {"deployment-bootstrap-prepare", "deployment-bootstrap-writers"}:
            if action.endswith("writers"):
                assert value["receipt"] == {"same-receipt": True}
            return {
                "code": "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED",
                "writers": {"verified-writers": True},
            }
        if action == "deployment-prepare":
            assert model.called
            if not ready:
                raise ValueError("ASC_INSTALL_RUNTIME_CONTROL_NOT_READY")
            return {
                "code": "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED",
                "receipt": {"same-receipt": True},
            }
        assert action == "deployment-quiesce" and ready
        assert value["receipt"] == {"same-receipt": True}
        return {
            "code": "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
            "activation": {"sealed": True},
        }

    monkeypatch.setattr(actor, "stage", stage)
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "restore_image": PROVIDER,
        "plan": {
            "installation_id": INSTALLATION,
            "control": {"project": PROJECT},
            "compute": {"backend": "metal"},
        },
    }
    if ready:
        result = actor.deploy(
            document,
            recovery_image=PROVIDER,
            state=fixture["root"],
            native_root=native_root,
        )
        handoff.assert_called_once()
        assert result["installation_ready"] is False
        assert result["model_connection_verified"] is False
        assert result["queue_resumed"] is False
    else:
        with pytest.raises(ValueError, match="RUNTIME_CONTROL_NOT_READY"):
            actor.deploy(
                document,
                recovery_image=PROVIDER,
                state=fixture["root"],
                native_root=native_root,
            )
        handoff.assert_not_called()
        assert "deployment-quiesce" not in events
    assert events.index("native-preflight") < events.index(
        "deployment-bootstrap-prepare"
    )
    assert events.index("native-preparation") < events.index("native-preflight")
    assert (
        events.index("egress-held")
        < events.index("model-transfer")
        < events.index("deployment-prepare")
    )
    wait.assert_not_called()
    assert suspend.call_count == (0 if resumed else 1)
    client.run.assert_not_called()
    assert (
        model.call_args.args[0] == native_root
        and model.call_args.args[1] == INSTALLATION
    )
    assert model.call_args.args[-1] == observed


def test_failed_native_preparation_stops_before_suspension_or_child_stages(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = fixture["actor"]
    stage = Mock()
    monkeypatch.setattr(actor, "stage", stage)
    monkeypatch.setattr(
        control.native_preparation,
        "ensure",
        Mock(side_effect=ValueError("ASC_NATIVE_INVITATION_REQUIRED")),
    )
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "restore_image": PROVIDER,
        "plan": {
            "installation_id": INSTALLATION,
            "control": {"project": PROJECT},
            "compute": {"backend": "metal"},
        },
    }
    with pytest.raises(ValueError, match="INVITATION_REQUIRED"):
        actor.deploy(
            document,
            recovery_image=PROVIDER,
            state=fixture["root"],
            native_root=fixture["root"] / "model",
        )
    stage.assert_not_called()
    fixture["client"].run.assert_not_called()
