"""Native coordination delegates budgets and never implements another timer."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_recovery as recovery_client  # noqa: E402
from asc_host_control import ControlRecovery  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

from advance_screening.installation_scope import ROLES  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
IMAGE = "sha256:" + "a" * 64
PROVIDER = "sha256:" + "b" * 64
PROJECT = "asc-control"


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import asc_host_control as control

    client = Mock(
        spec=RecoveryOperator,
        project=PROJECT,
        daemon="fixture-engine",
        endpoint="unix:///fixture/docker.sock",
        cache=tmp_path,
        docker="/usr/bin/docker",
    )
    targets = {
        "existing-"
        + role: {
            "expected": {
                "id": f"{i:064x}",
                "image": IMAGE,
                "project": PROJECT,
                "service": "advance-screening-" + role,
                "config_hash": "c" * 64,
            },
            "attempts": 0,
            "native_count": 0,
            "policy_limit": 3,
            "blocked": False,
            "code": "REPLACED_BUDGET_PRESERVED",
            "target_digest": "e" * 64,
        }
        for i, role in enumerate(sorted(ROLES), 10)
    }
    request = {
        "schema_version": 1,
        "daemon_id": "fixture-engine",
        "action": "replace",
        "targets": [
            {
                "name": name,
                "expected": {**row["expected"], "id": "f" * 64},
                "previous_native_count": 3,
                "replacement_image": IMAGE,
            }
            for name, row in targets.items()
        ],
    }
    stages: list[str] = []
    calls: list[list[str]] = []
    active = [False]
    compatible = [True]

    def command(*args: str) -> bytes:
        calls.append(list(args))
        if args[0] == "info":
            return b"fixture-engine\n"
        if args[:2] == ("image", "inspect"):
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {
                        "Labels": {
                            "io.aelev.asc.recovery-handoff": (
                                "1" if compatible[0] else "0"
                            ),
                            "io.aelev.asc.deployment-workflow": "1",
                            "io.aelev.asc.control-model-independent": "1",
                            "io.aelev.asc.training-quiescence": "1",
                            "io.aelev.asc.predecessor-retirement": "1",
                            "io.aelev.asc.compose-publication": "1",
                        }
                    },
                }
            ).encode()
        if args[:2] == ("volume", "inspect"):
            assert args[2] == PROJECT + "_operator"
            return json.dumps(
                {
                    "Driver": "local",
                    "Scope": "local",
                    "Options": None,
                    "Labels": {
                        "io.aelev.owner": "advance-screening",
                        "io.aelev.project": PROJECT,
                        "io.aelev.installation": INSTALLATION,
                        "io.aelev.role": "operator",
                    },
                }
            ).encode()
        assert args[:2] == ("container", "ls")
        return b"active-parent" if active[0] else b""

    def execute(args: list[str], raw: bytes, timeout: float | None) -> bytes:
        assert timeout is None and "--rm" in args and "--read-only" in args
        assert "--cap-add" not in args
        assert args[args.index("--network") + 1] == "none"
        assert args.count("--mount") == 2 and "--restart" not in args
        assert args[args.index("--entrypoint") + 2] == IMAGE
        value = json.loads(raw)
        stages.append(value["action"])
        base = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": INSTALLATION,
            "installation_ready": False,
            "queue_resumed": False,
        }
        if value["action"] == "prepare":
            answer = {
                **base,
                "code": "ASC_INSTALL_RECOVERY_HANDOFF_PREPARED",
                "request": request,
            }
        else:
            assert value["receipt"]["targets"] == targets
            answer = {
                **base,
                "code": "ASC_INSTALL_RECOVERY_HANDOFF_VERIFIED",
                "recovery_transferred": True,
            }
        return json.dumps(answer).encode()

    client.command.side_effect = command
    client.runner = Mock(side_effect=execute)
    client.run.return_value = {
        "schema_version": 1,
        "daemon_id": "fixture-engine",
        "targets": targets,
    }
    actor = ControlRecovery(client, INSTALLATION, IMAGE)
    launchd = Mock()
    operation = tmp_path / "egress-operation"
    monkeypatch.setattr(
        actor, "prepare_egress", Mock(return_value=(operation, launchd))
    )
    monkeypatch.setattr(
        control.egress_task, "state", Mock(return_value={"phase": "HELD"})
    )
    monkeypatch.setattr(
        control.egress_task, "hold", Mock(return_value={"timer_held": True})
    )
    monkeypatch.setattr(
        control.egress_task, "activate", Mock(return_value={"timer_active": True})
    )

    def ready(*args: Any) -> dict[str, bool]:
        with control.artifacts.instance_lock(tmp_path, "control-installation.lock"):
            return {"timer_active": True, "egress_cycle_verified": True}

    monkeypatch.setattr(control.egress_task, "ready", Mock(side_effect=ready))
    return dict(
        client=client,
        actor=actor,
        stages=stages,
        calls=calls,
        request=request,
        targets=targets,
        active=active,
        compatible=compatible,
        root=tmp_path,
    )


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return fixture["actor"].run(
        {"public": "activation-input"}, recovery_image=PROVIDER, state=fixture["root"]
    )


def test_native_chain_uses_existing_replace_and_fresh_status(
    fixture: dict[str, Any],
) -> None:
    assert run(fixture)["recovery_transferred"] is True
    assert fixture["stages"] == ["prepare", "confirm"]
    calls = fixture["client"].run.call_args_list
    assert [c.args[0]["action"] for c in calls] == ["replace", "status"]
    assert (
        calls[0].args[0] is fixture["request"] or calls[0].args[0] == fixture["request"]
    )
    assert all(c.kwargs["image"] == PROVIDER for c in calls)
    assert {r["expected"]["id"] for r in calls[1].args[0]["targets"]} == {
        r["expected"]["id"] for r in fixture["targets"].values()
    }


def test_public_failure_does_not_confirm_or_try_its_own_restart(
    fixture: dict[str, Any],
) -> None:
    fixture["client"].run.side_effect = ValueError("RECOVERY_OPERATION_UNCONFIRMED")
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        run(fixture)
    assert fixture["stages"] == ["prepare"] and fixture["client"].run.call_count == 1
    assert not any(
        "restart" in call or "stop" in call or "rm" in call for call in fixture["calls"]
    )


@pytest.mark.parametrize("wrong", ["active", "compatible"])
def test_existing_parent_or_old_protocol_is_not_bypassed(
    fixture: dict[str, Any], wrong: str
) -> None:
    fixture[wrong][0] = wrong == "active"
    with pytest.raises(ValueError, match="STILL_RUNNING|PROTOCOL_MISMATCH"):
        run(fixture)
    assert not fixture["stages"] and not fixture["client"].run.called


def test_scope_is_checked_before_the_public_operator(fixture: dict[str, Any]) -> None:
    fixture["request"]["targets"][0]["expected"]["project"] = "another-project"
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        run(fixture)
    assert not fixture["client"].run.called


@pytest.mark.parametrize(
    "code",
    [
        "ASC_INSTALL_RECOVERY_HANDOFF_NOT_PREPARED",
        "RECOVERY_TARGET_CHANGED",
        "do not expose arbitrary credentials",
        "ASC_INSTALL_BAD\nprivate",
    ],
)
def test_child_error_keeps_only_a_closed_safe_code(
    code: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = Mock(returncode=1, stderr=json.dumps({"code": code}).encode(), stdout=b"")
    monkeypatch.setattr(recovery_client.subprocess, "run", Mock(return_value=result))
    expected = (
        code
        if code.startswith(("ASC_INSTALL_", "RECOVERY_")) and "\n" not in code
        else "ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED"
    )
    with pytest.raises(ValueError) as error:
        recovery_client.execute(
            ["/usr/bin/docker", "--host", "unix:///fixture", "run"], b"", None
        )
    assert str(error.value) == expected


@pytest.mark.parametrize(
    "already_quiesced,writers_stopped", [(False, False), (True, False), (False, True)]
)
def test_full_deploy_drives_suspend_once_then_existing_handoff(
    fixture: dict[str, Any],
    already_quiesced: bool,
    writers_stopped: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = fixture["actor"]
    prepared = copy_public(fixture["request"])
    prepared["action"] = "suspend"
    for row in prepared["targets"]:
        row.pop("previous_native_count")
        row.pop("replacement_image")
    stages: list[str] = []

    def stage(value: dict[str, Any]) -> dict[str, Any]:
        stages.append(value["action"])
        if value["action"] == "deployment-prepare" and writers_stopped:
            return {
                "code": "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED",
                "receipt": {"targets": fixture["targets"]},
            }
        if value["action"] == "deployment-prepare" and not already_quiesced:
            return {
                "code": "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED",
                "request": prepared,
            }
        if value["action"] == "deployment-quiesce":
            assert value["receipt"]["targets"] == fixture["targets"]
        return {
            "code": "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
            "activation": {"sealed": True},
        }

    monkeypatch.setattr(actor, "stage", stage)
    handoff = Mock(
        return_value={"recovery_transferred": True, "installation_ready": False}
    )
    monkeypatch.setattr(actor, "handoff", handoff)
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": {"installation_id": INSTALLATION, "control": {"project": PROJECT}},
        "restore_image": IMAGE,
    }
    assert (
        actor.deploy(document, recovery_image=PROVIDER, state=fixture["root"])[
            "recovery_transferred"
        ]
        is True
    )
    assert stages == (
        ["deployment-prepare"]
        if already_quiesced
        else ["deployment-prepare", "deployment-quiesce"]
    )
    assert fixture["client"].run.call_count == (
        0 if already_quiesced or writers_stopped else 1
    )
    handoff.assert_called_once_with(
        {"sealed": True},
        recovery_image=PROVIDER,
        state=fixture["root"],
        remove_predecessors=False,
        compose_directory=None,
    )


def copy_public(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value))


@pytest.mark.parametrize(
    "action", ["deployment-quiesce", "deployment-bootstrap-writers"]
)
@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "receipt",
        "scope",
        "api-image",
        "host",
        "network-id",
        "network-driver",
        "network-drift",
    ],
)
def test_only_sql_guarded_coordinator_can_read_its_private_database_mount(
    fixture: dict[str, Any],
    action: str,
    defect: str,
) -> None:
    client, actor = fixture["client"], fixture["actor"]
    original = client.command.side_effect
    labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.project": PROJECT,
        "io.aelev.installation": INSTALLATION,
    }
    api = fixture["targets"]["existing-api"]["expected"]
    observations = 0

    def command(*args: str) -> bytes:
        if args[:2] == ("image", "inspect"):
            image = json.loads(original(*args))
            image["Config"]["Labels"].update(
                {
                    "io.aelev.asc.model-bootstrap": "1",
                    "io.aelev.asc.training-writer-handover": "1",
                }
            )
            return json.dumps(image).encode()
        if args[:2] == ("network", "inspect"):
            if args[2] == "c" * 64:
                return json.dumps(
                    {
                        "Name": "fixture-sql",
                        "Id": "d" * 64 if defect == "network-id" else "c" * 64,
                        "Driver": "host" if defect == "network-driver" else "bridge",
                        "Scope": "local",
                        "Ingress": False,
                        "ConfigOnly": False,
                    }
                ).encode()
            assert args[2] == PROJECT + "_access"
            return json.dumps(
                {
                    "Labels": {**labels, "io.aelev.role": "access"},
                    "Driver": "bridge",
                    "Internal": False,
                }
            ).encode()
        if args[:2] == ("container", "inspect"):
            nonlocal observations
            observations += 1
            assert args[2] == api["id"]
            return json.dumps(
                {
                    "Id": api["id"],
                    "Image": PROVIDER if defect == "api-image" else api["image"],
                    "Config": {
                        "Labels": {
                            "com.docker.compose." + name: api[field]
                            for name, field in (
                                ("project", "project"),
                                ("service", "service"),
                                ("config-hash", "config_hash"),
                            )
                        }
                    },
                    "HostConfig": {
                        "NetworkMode": "host" if defect == "host" else "fixture-sql"
                    },
                    "NetworkSettings": {
                        "Networks": {
                            "fixture-sql": {
                                "NetworkID": (
                                    "f" * 64
                                    if observations > 1 and defect == "network-drift"
                                    else "c" * 64
                                )
                            }
                        }
                    },
                }
            ).encode()
        if args[:3] == ("volume", "inspect", PROJECT + "_database"):
            return json.dumps(
                {
                    "Labels": {**labels, "io.aelev.role": "database"},
                    "Driver": "local",
                    "Scope": "local",
                    "Options": {},
                }
            ).encode()
        return original(*args)

    client.command.side_effect = command
    client.runner = Mock(
        return_value=json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": INSTALLATION,
            }
        ).encode()
    )
    receipt = {
        "schema_version": 1,
        "daemon_id": client.daemon,
        "targets": {
            "existing-api": {
                "expected": {**api, "project": "foreign"} if defect == "scope" else api,
                "blocked": True,
                "code": "OBSERVING" if defect == "receipt" else "OPERATOR_SUSPENDED",
            }
        },
    }
    request = {
        "action": action,
        "deployment": {"plan": {"host_gateway_aliases": ["database.fixture"]}},
        "receipt": receipt,
    }
    if defect != "none":
        with pytest.raises(ValueError, match="CONTROL_DATABASE_SCOPE_INVALID"):
            actor.stage(request)
        client.runner.assert_not_called()
        return
    actor.stage(request)
    args, _, timeout = client.runner.call_args.args
    assert timeout is None
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args.count("--cap-add") == 1
    assert args[args.index("--cap-add") + 1] == "DAC_READ_SEARCH"
    assert (
        "type=volume,source="
        + PROJECT
        + "_database,target=/run/secrets/database,readonly"
        in args
    )
    assert args[args.index("--add-host") + 1] == "database.fixture:host-gateway"
    assert args.count("--network") == 2
    assert "c" * 64 in args
    assert "--privileged" not in args


@pytest.mark.parametrize(
    "action",
    [
        "deployment-bootstrap-configuration",
        "deployment-bootstrap-prepare",
        "deployment-bootstrap-writers",
    ],
)
def test_bootstrap_refuses_old_operator_before_child_effects(
    fixture: dict[str, Any],
    action: str,
) -> None:
    with pytest.raises(ValueError, match="CONTROL_PROTOCOL_MISMATCH"):
        fixture["actor"].stage({"action": action})
    assert [command[0] for command in fixture["calls"]] == ["info", "image"]


@pytest.mark.parametrize(
    "action",
    [
        "deployment-prepare",
        "deployment-quiesce",
        "deployment-bootstrap-configuration",
        "deployment-bootstrap-prepare",
        "deployment-bootstrap-writers",
    ],
)
@pytest.mark.parametrize("capability", [None, "0", 1, True])
def test_deployment_requires_model_independent_operator_before_child_effects(
    fixture: dict[str, Any], action: str, capability: object
) -> None:
    original = fixture["client"].command.side_effect

    def command(*args: str) -> bytes:
        raw = bytes(original(*args))
        if args[:2] == ("image", "inspect"):
            row = json.loads(raw)
            labels = row["Config"]["Labels"]
            if capability is None:
                labels.pop("io.aelev.asc.control-model-independent")
            else:
                labels["io.aelev.asc.control-model-independent"] = capability
            return json.dumps(row).encode()
        return raw

    fixture["client"].command.side_effect = command
    with pytest.raises(ValueError, match="CONTROL_PROTOCOL_MISMATCH"):
        fixture["actor"].stage({"action": action})
    assert [item[0] for item in fixture["calls"]] == ["info", "image"]
    fixture["client"].run.assert_not_called()


@pytest.mark.parametrize("busy", [False, True])
def test_deploy_holds_after_preflight_and_activates_after_handoff(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    busy: bool,
) -> None:
    import asc_host_control as control

    actor, client = fixture["actor"], fixture["client"]
    events: list[str] = []
    operation, launchd = fixture["actor"].prepare_egress.return_value
    monkeypatch.setattr(
        actor,
        "prepare_egress",
        lambda _: (events.append("egress-prepare") or operation, launchd),
    )
    request = {
        "schema_version": 1,
        "daemon_id": client.daemon,
        "action": "suspend",
        "targets": [
            {"name": row["name"], "expected": row["expected"]}
            for row in fixture["request"]["targets"]
        ],
    }

    def stage(value: dict[str, Any]) -> dict[str, Any]:
        events.append(value["action"])
        if value["action"] == "deployment-prepare":
            return {
                "code": "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED",
                "request": request,
            }
        return {
            "code": "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
            "activation": {"sealed": True},
        }

    monkeypatch.setattr(actor, "stage", stage)
    monkeypatch.setattr(control.egress_task, "state", lambda _: {"phase": "PREPARED"})

    def hold(*_args: Any) -> dict[str, bool]:
        events.append("egress-hold")
        if busy and events.count("egress-hold") == 1:
            raise ValueError("ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS")
        return {"timer_held": True}

    monkeypatch.setattr(control.egress_task, "hold", hold)
    monkeypatch.setattr(control.time, "sleep", Mock())
    client.run.side_effect = lambda *_a, **_kw: events.append("suspend") or {
        "fixture_receipt": True
    }
    monkeypatch.setattr(
        actor,
        "handoff",
        lambda *_a, **_kw: events.append("handoff")
        or {"installation_ready": False, "queue_resumed": False},
    )
    monkeypatch.setattr(
        control.egress_task,
        "activate",
        lambda *_: events.append("egress-activate") or {"timer_active": True},
    )

    def ready(*_args: Any) -> dict[str, bool]:
        with control.artifacts.instance_lock(client.cache, "control-installation.lock"):
            events.append("fresh-cycle-outside-lock")
            return {"timer_active": True, "egress_cycle_verified": True}

    monkeypatch.setattr(control.egress_task, "ready", ready)
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": {"installation_id": INSTALLATION, "control": {"project": PROJECT}},
        "restore_image": IMAGE,
    }
    result = actor.deploy(document, recovery_image=PROVIDER, state=fixture["root"])
    assert events == [
        "egress-prepare",
        "deployment-prepare",
        "egress-hold",
        *(["egress-hold"] if busy else []),
        "suspend",
        "deployment-quiesce",
        "handoff",
        "egress-activate",
        "fresh-cycle-outside-lock",
    ]
    assert result["egress_cycle_verified"] and result["queue_resumed"] is False


def test_invalid_preflight_never_disables_timer_or_suspends_roles(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import asc_host_control as control

    actor = fixture["actor"]
    monkeypatch.setattr(actor, "stage", Mock(return_value={"code": "WRONG"}))
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": {"installation_id": INSTALLATION, "control": {"project": PROJECT}},
        "restore_image": IMAGE,
    }
    with pytest.raises(ValueError, match="RECEIPT_INVALID"):
        actor.deploy(document, recovery_image=PROVIDER, state=fixture["root"])
    control.egress_task.hold.assert_not_called()
    control.egress_task.activate.assert_not_called()
    fixture["client"].run.assert_not_called()


def test_automatic_egress_plan_uses_canonical_image_and_no_manual_paths(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import asc_host_control as control

    actor, client = fixture["actor"], fixture["client"]
    document = {"plan": {"images": {"gateway_operator": PROVIDER}}}
    events: list[str] = []
    launchd = Mock()
    monkeypatch.setattr(control.egress_task, "Launchd", Mock(return_value=launchd))
    monkeypatch.setattr(
        control.egress_binding.packages,
        "acquire",
        lambda *_: events.append("reader-before-stage"),
    )
    monkeypatch.setattr(
        actor, "stage", lambda v: events.append(v["action"]) or {"binding": "fixture"}
    )
    native = {"native": "fixture"}
    monkeypatch.setattr(
        control.egress_binding,
        "prepare",
        lambda *_: events.append("native-plan") or native,
    )
    prepared = Mock(return_value=client.cache / "task-operation")
    monkeypatch.setattr(control.egress_task, "prepare", prepared)
    result = ControlRecovery.prepare_egress(actor, document)
    generation = control.egress_task.digest(json.dumps(native, sort_keys=True).encode())
    prepared.assert_called_once_with(
        client.cache
        / ("egress-binding-" + INSTALLATION)
        / ("generation-" + generation)
        / "binding.json",
        client,
        launchd,
    )
    assert events == ["reader-before-stage", "deployment-egress-prepare", "native-plan"]
    assert result == (client.cache / "task-operation", launchd)


@pytest.mark.parametrize("busy_stage", ["binding", "task"])
def test_readonly_busy_retry_never_repeats_parent_preparation_or_renewal(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, busy_stage: str
) -> None:
    import asc_host_control as control

    actor, client = fixture["actor"], fixture["client"]
    monkeypatch.setattr(control.egress_task, "Launchd", Mock())
    acquire = Mock()
    monkeypatch.setattr(control.egress_binding.packages, "acquire", acquire)
    stage = Mock(return_value={"public": "binding"})
    monkeypatch.setattr(actor, "stage", stage)
    failure = ValueError("ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS")
    native = {"native": "fixture"}
    read = Mock(
        side_effect=[failure, native] if busy_stage == "binding" else None,
        return_value=native,
    )
    prepare = Mock(
        side_effect=(
            [failure, client.cache / "operation"] if busy_stage == "task" else None
        ),
        return_value=client.cache / "operation",
    )
    monkeypatch.setattr(control.egress_binding, "prepare", read)
    monkeypatch.setattr(control.egress_task, "prepare", prepare)
    monkeypatch.setattr(control.time, "sleep", Mock())
    assert (
        ControlRecovery.prepare_egress(
            actor, {"plan": {"images": {"gateway_operator": PROVIDER}}}
        )[0]
        == client.cache / "operation"
    )
    stage.assert_called_once()
    acquire.assert_called_once()
    assert read.call_count == 2
    assert prepare.call_count == (2 if busy_stage == "task" else 1)
    client.run.assert_not_called()


def test_publication_is_after_retirement_and_another_fresh_status(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import asc_host_control as control

    actor = fixture["actor"]
    stages: list[str] = []

    def stage(value: dict[str, Any]) -> dict[str, Any]:
        action = value["action"]
        stages.append(action)
        if action == "prepare":
            return {
                "code": "ASC_INSTALL_RECOVERY_HANDOFF_PREPARED",
                "request": fixture["request"],
            }
        if action == "publication-prepare":
            assert fixture["client"].run.call_count == 3
            return {"fixture_export": True}
        return {
            "code": (
                "ASC_INSTALL_RECOVERY_HANDOFF_VERIFIED"
                if action == "confirm"
                else "ASC_INSTALL_PREDECESSORS_RETIRED_NOT_PUBLISHED"
            ),
            "predecessors_removed": True,
            "recovery_transferred": True,
            "installation_ready": False,
            "queue_resumed": False,
        }

    directory = fixture["root"] / "service"
    monkeypatch.setattr(actor, "stage", stage)
    monkeypatch.setattr(control.compose_publication, "preflight", Mock())
    installed = Mock(return_value={"compose_selected": True})
    monkeypatch.setattr(control.compose_publication, "install", installed)
    result = actor.run(
        {"sealed": True},
        recovery_image=PROVIDER,
        state=fixture["root"],
        remove_predecessors=True,
        compose_directory=directory,
    )
    assert result["compose_selected"]
    assert stages == [
        "prepare",
        "confirm",
        "retire-predecessors",
        "publication-prepare",
    ]
    installed.assert_called_once_with(
        {"fixture_export": True}, fixture["client"], INSTALLATION, directory
    )


def test_publication_without_retirement_is_rejected_before_actions(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="COMPOSE_RETIREMENT_REQUIRED"):
        fixture["actor"].run(
            {"sealed": True},
            recovery_image=PROVIDER,
            state=fixture["root"],
            compose_directory=fixture["root"] / "service",
        )
    assert not fixture["client"].acquire.called and not fixture["calls"]


def test_retirement_is_opt_in_after_public_confirmation(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    actor = fixture["actor"]
    original = actor.stage
    values: list[dict[str, Any]] = []

    def stage(value: dict[str, Any]) -> dict[str, Any]:
        if value["action"] != "retire-predecessors":
            return original(value)
        values.append(value)
        return {
            "code": "ASC_INSTALL_PREDECESSORS_RETIRED_NOT_PUBLISHED",
            "predecessors_removed": True,
            "installation_ready": False,
            "queue_resumed": False,
        }

    monkeypatch.setattr(actor, "stage", stage)
    assert actor.run(
        {"public": "activation-input"},
        recovery_image=PROVIDER,
        state=fixture["root"],
        remove_predecessors=True,
    )["predecessors_removed"]
    assert (
        fixture["stages"] == ["prepare", "confirm"]
        and fixture["client"].run.call_count == 2
    )
    assert len(values) == 1 and values[0]["allow_remove_stopped_predecessors"] is True
    assert values[0]["receipt"]["targets"] == fixture["targets"]


def test_old_operator_cannot_receive_retirement_request(
    fixture: dict[str, Any],
) -> None:
    original = fixture["client"].command.side_effect

    def command(*args: str) -> bytes:
        raw = original(*args)
        if args[:2] == ("image", "inspect"):
            value = json.loads(raw)
            value["Config"]["Labels"].pop("io.aelev.asc.predecessor-retirement")
            return json.dumps(value).encode()
        return raw

    fixture["client"].command.side_effect = command
    with pytest.raises(ValueError, match="PROTOCOL_MISMATCH"):
        fixture["actor"].stage({"action": "retire-predecessors"})
    fixture["client"].runner.assert_not_called()


def test_old_operator_cannot_receive_native_egress_preparation(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="PROTOCOL_MISMATCH"):
        fixture["actor"].stage({"action": "deployment-egress-prepare"})
    fixture["client"].runner.assert_not_called()


@pytest.mark.parametrize("foreign", [None, "access", "database"])
def test_quiesce_alone_gets_exact_owned_database_and_access_network(
    fixture: dict[str, Any],
    foreign: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asc_host_control as control

    # Source-network authority is covered by the guarded coordinator tests;
    # this case independently rejects foreign database/access resources.
    monkeypatch.setattr(control, "guard_networks", Mock(return_value=[]))
    client = fixture["client"]
    original = client.command.side_effect

    def command(*args: str) -> bytes:
        if args[:3] in (
            ("network", "inspect", PROJECT + "_access"),
            ("volume", "inspect", PROJECT + "_database"),
        ):
            role = "access" if args[0] == "network" else "database"
            return json.dumps(
                {
                    "Driver": "bridge" if role == "access" else "local",
                    "Internal": False,
                    "Scope": "local",
                    "Options": None,
                    "Labels": {
                        "io.aelev.owner": (
                            "foreign" if foreign == role else "advance-screening"
                        ),
                        "io.aelev.project": PROJECT,
                        "io.aelev.installation": INSTALLATION,
                        "io.aelev.role": role,
                    },
                }
            ).encode()
        return original(*args)

    client.command.side_effect = command

    def execute(args: list[str], raw: bytes, timeout: float | None) -> bytes:
        assert timeout is None and json.loads(raw)["action"] == "deployment-quiesce"
        assert args[args.index("--network") + 1] == PROJECT + "_access"
        assert args.count("--mount") == 3
        assert (
            "type=volume,source="
            + PROJECT
            + "_database,target=/run/secrets/database,readonly"
            in args
        )
        assert "sql.example:host-gateway" in args
        return json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": INSTALLATION,
            }
        ).encode()

    client.runner.side_effect = execute
    value = {
        "action": "deployment-quiesce",
        "deployment": {"plan": {"host_gateway_aliases": ["sql.example"]}},
    }
    if foreign:
        with pytest.raises(ValueError, match="DATABASE_SCOPE_INVALID"):
            fixture["actor"].stage(value)
        assert not client.runner.called
    else:
        fixture["actor"].stage(value)
        client.runner.assert_called_once()


def test_deploy_scope_rejected_before_volume_or_provider_actions(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        fixture["actor"].deploy(
            {"owner": "another"}, recovery_image=PROVIDER, state=fixture["root"]
        )
    assert not fixture["client"].run.called and not fixture["calls"]


@pytest.mark.parametrize(
    "mode", ["fresh", "hidden-existing", "foreign", "changed-daemon"]
)
def test_operator_volume_bootstrap_creates_only_proven_absent_local_owned_volume(
    fixture: dict[str, Any],
    mode: str,
) -> None:
    client = fixture["client"]
    created = [False]
    commands: list[tuple[str, ...]] = []
    original = client.command.side_effect

    def command(*args: str) -> bytes:
        commands.append(args)
        if args[0] == "info" and mode == "changed-daemon":
            return b"another-engine"
        if args[:2] == ("volume", "inspect"):
            if mode in {"fresh", "hidden-existing"} and not created[0]:
                raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")
            value = json.loads(original(*args))
            if mode == "foreign":
                value["Labels"]["io.aelev.installation"] = "another-installation"
            return json.dumps(value).encode()
        if args[:2] == ("volume", "ls"):
            return (
                (PROJECT + "_operator").encode() if mode == "hidden-existing" else b""
            )
        if args[:2] == ("volume", "create"):
            assert args[-1] == PROJECT + "_operator" and "--driver" in args
            assert "io.aelev.installation=" + INSTALLATION in args
            created[0] = True
            return (PROJECT + "_operator").encode()
        return original(*args)

    client.command.side_effect = command
    if mode == "fresh":
        fixture["actor"].ensure_operator()
        assert created[0]
    else:
        with pytest.raises(ValueError, match="DAEMON_CHANGED|OPERATOR_VOLUME_INVALID"):
            fixture["actor"].ensure_operator()
        assert not created[0]
