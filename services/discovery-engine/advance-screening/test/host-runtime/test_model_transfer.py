"""Native handover phases use real private journals with simulated OS actions."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_native_connection_generation import fixture as connection_fixture
from test_native_connection_generation import prepare
from test_native_installation_state import installation

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_installation_state as configuration  # noqa: E402
import asc_host_model_transfer as transfer  # noqa: E402
import asc_host_services as services  # noqa: E402

_REGISTERED = (installation, connection_fixture)


@pytest.fixture
def fixture(
    connection_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data = connection_fixture
    root = data["root"]
    candidate = data["candidate"]
    candidate["python"] = sys.executable
    old = {k: v for k, v in candidate.items() if k != "native_compute"}
    artifacts.save(root / "config.json", old)
    operation = prepare(data)
    path = root / "service.plist"
    original = services.document("Darwin", services.arguments(old, root), root)
    path.write_bytes(original)
    path.chmod(0o600)
    monkeypatch.setattr(services, "service_path", lambda _system: path)
    observed = {
        "owner": "advance-screening",
        "schema_version": 1,
        "state": "READY",
        "source_config_sha256": configuration.sha(configuration.current(root) or b""),
        "target_config_sha256": artifacts.digest(operation / "target.json"),
        "model_sha256": old["model_digest"],
        "engine_sha256": old["binary_digest"],
        "adapter_sha256": None,
        "run_id": str(uuid4()),
        "supervisor_pid": 1234,
        "backend_port": old["port"],
        "observed_at": datetime.now(UTC).isoformat(),
    }
    status = {
        "owner": "advance-screening",
        "state": "READY",
        "run_id": observed["run_id"],
        "supervisor_pid": observed["supervisor_pid"],
        "model_digest": old["model_digest"],
        "engine_digest": old["binary_digest"],
        "adapter_digest": None,
    }
    artifacts.save(root / "status.json", status)
    proof = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": data["invitation"]["installation_id"],
        "code": "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED",
        "request_sha256": "b" * 64,
        "stopped": {"api": "c" * 64, "trainer": "d" * 64},
        "runtime_switched": False,
        "queue_resumed": False,
    }
    events: list[str] = []
    actor = Mock(spec=transfer.Launchd)
    actual = {"present": True, "disabled": False}
    lost: dict[str, str] = {}

    def phase() -> str:
        return json.loads((operation / "model-transfer-state.json").read_bytes())[
            "phase"
        ]

    def disable() -> None:
        assert phase() == "DISABLE_INTENT"
        events.append("disable")
        if lost.get("disable") == "before":
            raise RuntimeError("LOST_ACK")
        actual["disabled"] = True
        if lost.get("disable") == "after":
            raise RuntimeError("LOST_ACK")

    def bootout() -> None:
        assert phase() == "BOOTOUT_INTENT" and actual["disabled"]
        events.append("bootout")
        actual["present"] = False
        artifacts.save(root / "status.json", {**status, "state": "STOPPED"})
        if lost.get("bootout") == "after":
            raise RuntimeError("LOST_ACK")

    actor.disable.side_effect = disable
    actor.bootout.side_effect = bootout
    actor.disabled.side_effect = lambda: actual["disabled"]
    actor.absent.side_effect = lambda: not actual["present"]
    monkeypatch.setattr(transfer.observation, "observe", Mock(return_value=observed))

    def registered(_root: Path, config: dict[str, Any]) -> tuple[int, str]:
        assert actual["present"]
        return (1235 if config.get("native_compute") else 1234, "f" * 64)

    monkeypatch.setattr(transfer.observation, "registered", registered)
    monkeypatch.setattr(transfer, "child", Mock(return_value=2345))
    monkeypatch.setattr(transfer, "gone", Mock(return_value=True))
    monkeypatch.setattr(transfer, "closed", Mock(return_value=True))
    monkeypatch.setattr(transfer.learning, "pending", Mock(return_value=None))

    def stopped() -> None:
        assert not actual["present"] and actual["disabled"]

    def apply(root: Path, *, no_start: bool, quiet: bool) -> None:
        assert no_start and quiet and phase() == "STOPPED"
        events.append("apply")
        configuration.apply(
            root,
            operation,
            require_stopped=stopped,
            require_idle=lambda: None,
            exports=lambda _: None,
            verify_package=transfer.installer.verify_bundle,
        )
        if lost.get("apply") == "after":
            raise RuntimeError("LOST_ACK")

    def start(config: dict[str, Any], _root: Path) -> None:
        assert phase() == "START_INTENT" and config == candidate
        assert not actual["present"] and actual["disabled"]
        assert configuration.phase(operation) == "EXPORTED"
        events.append("start")
        path.write_bytes(
            services.document("Darwin", services.arguments(candidate, root), root)
        )
        actual.update(present=True, disabled=False)
        if lost.get("start") == "after":
            raise RuntimeError("LOST_ACK")

    monkeypatch.setattr(transfer.installer, "apply_prepared", apply)
    monkeypatch.setattr(services, "start", start)
    return {
        **data,
        "operation": operation,
        "observed": observed,
        "proof": proof,
        "events": events,
        "actor": actor,
        "phase": phase,
        "lost": lost,
        "actual": actual,
        "definition": original,
        "path": path,
    }


def run(data: dict[str, Any]) -> dict[str, Any]:
    return transfer.transfer(
        data["root"],
        data["invitation"]["installation_id"],
        "a" * 64,
        data["proof"],
        data["observed"],
        launchd=data["actor"],
    )


def test_order_is_durable_and_repeat_never_restarts_model(
    fixture: dict[str, Any],
) -> None:
    answer = run(fixture)
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]
    assert fixture["phase"]() == "STARTED"
    assert answer["code"] == "ASC_NATIVE_MODEL_STARTED_PREFLIGHT_REQUIRED"
    assert answer["installation_ready"] is answer["queue_resumed"] is False
    assert transfer.source(fixture["root"]) == fixture["observed"]
    assert run(fixture) == answer
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]
    assert (fixture["operation"] / "model-transfer.plist").read_bytes() == fixture[
        "definition"
    ]


@pytest.mark.parametrize("step", ["disable", "bootout", "apply", "start"])
def test_lost_ack_reconciles_actual_effect_without_duplicate_dispatch(
    fixture: dict[str, Any], step: str
) -> None:
    fixture["lost"][step] = "after"
    with pytest.raises(RuntimeError, match="LOST_ACK"):
        run(fixture)
    fixture["lost"].clear()
    assert run(fixture)["runtime_started"] is True
    assert (
        fixture["events"].count("disable")
        == fixture["events"].count("bootout")
        == fixture["events"].count("start")
        == 1
    )
    assert fixture["events"].count("apply") == (2 if step == "apply" else 1)


def test_ambiguous_dispatch_is_not_blindly_repeated(fixture: dict[str, Any]) -> None:
    fixture["lost"]["disable"] = "before"
    with pytest.raises(RuntimeError, match="LOST_ACK"):
        run(fixture)
    fixture["lost"].clear()
    with pytest.raises(ValueError, match="TRANSFER_UNCONFIRMED"):
        run(fixture)
    assert fixture["events"] == ["disable"]
    assert fixture["phase"]() == "DISABLE_INTENT"


def test_acknowledged_bootout_waits_for_registration_removal_without_redispatch(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remaining = [3]

    def absent() -> bool:
        if not fixture["actual"]["present"] and remaining[0]:
            remaining[0] -= 1
            return False
        return not fixture["actual"]["present"]

    fixture["actor"].absent.side_effect = absent
    monkeypatch.setattr(transfer.time, "sleep", lambda _seconds: None)
    assert run(fixture)["runtime_started"] is True
    fixture["actor"].bootout.assert_called_once()


@pytest.mark.parametrize(
    "bad", ["writer", "installation", "source", "disabled", "definition"]
)
def test_failed_exact_scope_has_no_service_effect(
    fixture: dict[str, Any], bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if bad == "writer":
        fixture["proof"]["stopped"].pop("trainer")
    elif bad == "installation":
        fixture["proof"]["installation_id"] = str(uuid4())
    elif bad == "source":
        observed = {**fixture["observed"], "run_id": str(uuid4())}
        monkeypatch.setattr(
            transfer.observation, "observe", Mock(return_value=observed)
        )
    elif bad == "disabled":
        fixture["actual"]["disabled"] = True
    else:
        fixture["actor"].disable.side_effect = RuntimeError("LOST_ACK")
        with pytest.raises(RuntimeError):
            run(fixture)
        fixture["path"].write_bytes(b"changed fixture")
    with pytest.raises(ValueError):
        run(fixture)
    assert not fixture["events"]


@pytest.mark.parametrize("missing", ["supervisor", "child", "port", "lease", "status"])
def test_nonquiescent_model_never_applies_or_starts(
    fixture: dict[str, Any],
    missing: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if missing in {"supervisor", "child"}:
        blocked = 1234 if missing == "supervisor" else 2345
        monkeypatch.setattr(transfer, "gone", lambda pid: pid != blocked)
    elif missing == "port":
        monkeypatch.setattr(transfer, "closed", lambda _port: False)
    elif missing == "status":
        old = fixture["actor"].bootout.side_effect

        def stopped() -> None:
            old()
            value = json.loads((fixture["root"] / "status.json").read_bytes())
            artifacts.save(fixture["root"] / "status.json", {**value, "state": "READY"})

        fixture["actor"].bootout.side_effect = stopped
    monkeypatch.setattr(transfer.time, "monotonic", Mock(side_effect=[0, 46]))
    if missing == "lease":
        with artifacts.instance_lock(fixture["root"], "runtime.lock"), pytest.raises(
            ValueError
        ):
            run(fixture)
    else:
        with pytest.raises(ValueError):
            run(fixture)
    assert fixture["events"] == ["disable", "bootout"]
    assert fixture["phase"]() == "STOPPING"
