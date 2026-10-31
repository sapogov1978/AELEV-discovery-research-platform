"""Use the original compute request without forwarding its bootstrap secret."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_control as control  # noqa: E402


@pytest.mark.parametrize("original", [True, False])
def test_connect_uses_same_plan_without_recovery_parameters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    original: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = public_plan()
    document = {"owner": "advance-screening", "schema_version": 1, "plan": plan}
    if original:
        document["bootstrap_channel"] = {"code": "synthetic-secret-not-forwarded"}
    else:
        document["action"] = "compute-connect"
    path = tmp_path / "request.json"
    artifacts.save(path, document)
    client = Mock()
    actor = Mock()
    actor.stage.return_value = {"owner": "advance-screening", "binding_applied": True}
    monkeypatch.setattr(control, "RecoveryOperator", Mock(return_value=client))
    monkeypatch.setattr(control, "ControlRecovery", Mock(return_value=actor))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "control",
            "--connect",
            "--request",
            str(path),
            "--endpoint",
            "unix:///fixture/docker.sock",
            "--daemon-id",
            "isolated-engine",
            "--project",
            plan["control"]["project"],
            "--installation-id",
            plan["installation_id"],
            "--installer",
            "sha256:" + "a" * 64,
            "--cache",
            str(tmp_path / "cache"),
        ],
    )
    control.main()
    actor.stage.assert_called_once_with(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "compute-connect",
            "plan": plan,
        }
    )
    actor.deploy.assert_not_called()
    actor.run.assert_not_called()
    assert "synthetic-secret" not in capsys.readouterr().out


def test_stage_rejects_old_installer_before_starting_coordinator(
    tmp_path: Path,
) -> None:
    client = Mock(project="asc-control", daemon="isolated-engine")
    client.command.side_effect = [
        b"isolated-engine",
        json.dumps(
            {
                "Id": "sha256:" + "a" * 64,
                "Config": {"Labels": {"io.aelev.asc.recovery-handoff": "1"}},
            }
        ).encode(),
    ]
    actor = control.ControlRecovery(
        client, public_plan()["installation_id"], "sha256:" + "a" * 64
    )
    with pytest.raises(ValueError, match="PROTOCOL_MISMATCH"):
        actor.stage({"action": "compute-connect"})
    client.runner.assert_not_called()
