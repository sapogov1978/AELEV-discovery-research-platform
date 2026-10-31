"""The existing task drains before replacement; uncertainty never forces a start."""

from __future__ import annotations

import json
import os
import plistlib
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_egress_cycle import fixture as egress_fixture  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_egress_task as task  # noqa: E402


@pytest.fixture
def fixture(request: pytest.FixtureRequest) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("egress_fixture")
    backend: dict[str, Any] = {
        "registered": True,
        "disabled": False,
        "pid": 12345,
        "runs": 12,
        "calls": [],
        "failure": None,
    }
    backend["definition"] = plistlib.loads(data["definition"].read_bytes())

    def runner(args: list[str], read_only: bool) -> subprocess.CompletedProcess[bytes]:
        action = args[0]
        if action == "print-disabled":
            assert read_only
            label = backend["definition"]["Label"]
            return subprocess.CompletedProcess(
                args,
                0,
                (
                    'disabled services = {\n\t"'
                    + label
                    + '" => '
                    + ("disabled" if backend["disabled"] else "enabled")
                    + "\n}\n"
                ).encode(),
                b"",
            )
        if action == "print":
            assert read_only
            if not backend["registered"]:
                return subprocess.CompletedProcess(
                    args,
                    113,
                    b"",
                    (
                        'Could not find service "'
                        + backend["definition"]["Label"]
                        + '" in domain for user gui'
                    ).encode(),
                )
            definition = backend["definition"]
            rows = [
                args[1] + " = {",
                "\tpath = " + str(data["definition"]),
                "\ttype = LaunchAgent",
                "\tstate = " + ("running" if backend["pid"] else "not running"),
                "\tprogram = " + definition["ProgramArguments"][0],
                "\targuments = {",
            ]
            rows += ["\t\t" + a for a in definition["ProgramArguments"]]
            rows += [
                "\t}",
                "\truns = " + str(backend["runs"]),
                "\trun interval = " + str(definition["StartInterval"]) + " seconds",
            ]
            if backend["pid"]:
                rows += ["\tpid = " + str(backend["pid"])]
            return subprocess.CompletedProcess(
                args, 0, ("\n".join(rows) + "\n}\n").encode(), b""
            )
        assert not read_only
        backend["calls"].append(action)
        failure = backend["failure"]
        if failure == (action, "before"):
            backend["failure"] = None
            raise ValueError("ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED")
        if action == "disable":
            backend["disabled"] = True
        elif action == "bootout":
            assert backend["pid"] is None and backend["disabled"]
            backend["registered"] = False
        elif action == "enable":
            backend["disabled"] = False
        else:
            assert (
                action == "bootstrap"
                and not backend["registered"]
                and not backend["disabled"]
            )
            backend["registered"] = True
            backend["definition"] = plistlib.loads(data["definition"].read_bytes())
        if failure == (action, "after"):
            backend["failure"] = None
            raise ValueError("ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    data.update(backend=backend, launchd=task.Launchd(runner))
    return data


def prepare(data: dict[str, Any]) -> Path:
    return task.prepare(data["path"], data["client"], data["launchd"])


def hold(data: dict[str, Any], root: Path) -> dict[str, Any]:
    return task.hold(root, data["client"], data["launchd"])


def activate(data: dict[str, Any], root: Path) -> dict[str, Any]:
    return task.activate(root, data["client"], data["launchd"])


def restore(data: dict[str, Any], root: Path) -> dict[str, Any]:
    return task.restore_source(root, data["client"], data["launchd"])


def held(data: dict[str, Any]) -> Path:
    data["backend"]["pid"] = None
    root = prepare(data)
    assert hold(data, root)["timer_held"]
    return root


def test_cancel_hold_restores_exact_original_task_without_changing_plist(
    fixture: dict[str, Any],
) -> None:
    original = fixture["definition"].read_bytes()
    root = held(fixture)
    answer = restore(fixture, root)
    assert answer["code"] == "ASC_INSTALL_EGRESS_TASK_SOURCE_RESTORED"
    assert answer["timer_active"] and not answer["timer_held"]
    assert not answer["installation_ready"] and not answer["queue_resumed"]
    assert restore(fixture, root) == answer
    assert fixture["definition"].read_bytes() == original
    assert (root / "source.plist").read_bytes() == original
    assert fixture["backend"]["calls"] == ["disable", "bootout", "enable", "bootstrap"]
    for action in (hold, activate, prepare):
        with pytest.raises(ValueError):
            if action is prepare:
                action(fixture)
            else:
                action(fixture, root)


@pytest.mark.parametrize("action", ["enable", "bootstrap"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_cancel_hold_reconciles_lost_reply_and_never_redispatches(
    fixture: dict[str, Any], action: str, when: str
) -> None:
    root = held(fixture)
    fixture["backend"]["failure"] = (action, when)
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        restore(fixture, root)
    if when == "after":
        assert restore(fixture, root)["timer_active"]
    else:
        with pytest.raises(ValueError, match="UNCONFIRMED"):
            restore(fixture, root)
    assert fixture["backend"]["calls"].count(action) == 1


@pytest.mark.parametrize("disabled", [True, False])
def test_cancelled_task_is_not_resurrected_after_manual_stop(
    fixture: dict[str, Any], disabled: bool
) -> None:
    root = held(fixture)
    assert restore(fixture, root)["timer_active"]
    calls = fixture["backend"]["calls"].copy()
    fixture["backend"].update(registered=False, disabled=disabled)
    with pytest.raises(ValueError, match="MANUALLY_STOPPED"):
        restore(fixture, root)
    assert fixture["backend"]["calls"] == calls


@pytest.mark.parametrize("phase", ["PREPARED", "WRITING", "ACTIVE"])
def test_cancel_refuses_unheld_or_activating_operation(
    fixture: dict[str, Any], phase: str
) -> None:
    root = prepare(fixture) if phase == "PREPARED" else held(fixture)
    if phase != "PREPARED":
        task.save(root, task.state(root), phase)
    calls = fixture["backend"]["calls"].copy()
    with pytest.raises(ValueError, match="SOURCE_NOT_HELD"):
        restore(fixture, root)
    assert fixture["backend"]["calls"] == calls


def test_cancel_refuses_revoked_approval_before_any_launchd_change(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = held(fixture)
    calls = fixture["backend"]["calls"].copy()
    monkeypatch.setattr(
        task.cycle, "guard", Mock(side_effect=ValueError("EGRESS_REVOKED"))
    )
    with pytest.raises(ValueError, match="EGRESS_REVOKED"):
        restore(fixture, root)
    assert task.state(root)["phase"] == "HELD"
    assert fixture["backend"]["calls"] == calls


def test_cancel_refuses_changed_original_definition(fixture: dict[str, Any]) -> None:
    root = held(fixture)
    calls = fixture["backend"]["calls"].copy()
    fixture["definition"].write_bytes(b"changed")
    with pytest.raises(ValueError, match="TASK_CHANGED"):
        restore(fixture, root)
    assert fixture["backend"]["calls"] == calls


def restore_arguments(data: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "asc_host_egress_task.py",
            "--restore-source",
            "--endpoint",
            data["client"].endpoint,
            "--daemon-id",
            data["client"].daemon,
            "--project",
            data["client"].project,
            "--installation-id",
            task.cycle.load(data["path"], data["client"])[0]["installation_id"],
            "--cache",
            str(data["client"].cache),
        ],
    )
    previous_command = data["client"].command.side_effect

    def command(*arguments: str, **kwargs: Any) -> bytes:
        if arguments == ("info", "--format", "{{.ID}}"):
            return data["observed_daemon"].encode()
        return previous_command(*arguments, **kwargs)

    data["observed_daemon"] = data["client"].daemon
    data["client"].command.side_effect = command
    monkeypatch.setattr(task, "RecoveryOperator", Mock(return_value=data["client"]))
    monkeypatch.setattr(task, "Launchd", Mock(return_value=data["launchd"]))


def test_restore_cli_needs_no_service_deployment_or_model(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held(fixture)
    restore_arguments(fixture, monkeypatch)
    task.restore_main()
    answer = json.loads(capsys.readouterr().out)
    assert answer["code"] == "ASC_INSTALL_EGRESS_TASK_SOURCE_RESTORED"
    assert not answer["installation_ready"] and not answer["queue_resumed"]
    assert fixture["backend"]["calls"] == ["disable", "bootout", "enable", "bootstrap"]


@pytest.mark.parametrize("cause", ["daemon", "platform", "busy", "error"])
def test_restore_cli_refuses_wrong_scope_or_busy_coordinator_without_leaking_errors(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cause: str,
) -> None:
    root = held(fixture)
    restore_arguments(fixture, monkeypatch)
    calls = fixture["backend"]["calls"].copy()
    if cause == "daemon":
        fixture["observed_daemon"] = "another-engine"
    elif cause == "platform":
        fixture["client"].system = "Linux"
    elif cause == "error":
        fixture["client"].command.side_effect = OSError(
            "private diagnostic must not escape"
        )
    if cause == "busy":
        with (
            task.artifacts.instance_lock(
                fixture["client"].cache, "control-installation.lock"
            ),
            pytest.raises(SystemExit),
        ):
            task.restore_main()
    else:
        with pytest.raises(SystemExit):
            task.restore_main()
    diagnostic = capsys.readouterr()
    assert not diagnostic.out and "private diagnostic" not in diagnostic.err
    assert set(json.loads(diagnostic.err)) == {"code"}
    assert fixture["backend"]["calls"] == calls
    assert task.state(root)["phase"] == "HELD"


def test_drain_preserves_running_process_and_only_action_changes(
    fixture: dict[str, Any],
) -> None:
    original = fixture["definition"].read_bytes()
    root = prepare(fixture)
    assert prepare(fixture) == root and not fixture["backend"]["calls"]
    assert hold(fixture, root)["code"] == "ASC_INSTALL_EGRESS_TASK_DRAINING"
    assert hold(fixture, root)["code"] == "ASC_INSTALL_EGRESS_TASK_DRAINING"
    assert fixture["backend"]["calls"] == ["disable"]
    assert fixture["definition"].read_bytes() == original
    assert fixture["backend"]["pid"] == 12345
    fixture["backend"]["pid"] = None
    assert hold(fixture, root)["timer_held"]
    assert hold(fixture, root)["timer_held"]
    assert fixture["backend"]["calls"] == ["disable", "bootout"]
    assert activate(fixture, root)["timer_active"]
    changed = plistlib.loads(fixture["definition"].read_bytes())
    old = plistlib.loads(original)
    assert {k: v for k, v in old.items() if k != "ProgramArguments"} == {
        k: v for k, v in changed.items() if k != "ProgramArguments"
    }
    assert changed["ProgramArguments"][-2:] == ["--docker", "/usr/bin/docker"]
    assert changed["ProgramArguments"][1] == "-B"
    assert prepare(fixture) == root and activate(fixture, root)["timer_active"]
    assert fixture["backend"]["calls"] == ["disable", "bootout", "enable", "bootstrap"]
    assert (root / "source.plist").read_bytes() == original
    assert not task.confirm(root, fixture["client"], fixture["launchd"])[
        "installation_ready"
    ]


@pytest.mark.parametrize("action", ["disable", "bootout", "enable", "bootstrap"])
def test_lost_reply_is_reconciled_without_repeating_the_action(
    fixture: dict[str, Any], action: str
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    fixture["backend"]["failure"] = (action, "after")
    if action in {"disable", "bootout"}:
        with pytest.raises(ValueError, match="UNCONFIRMED"):
            hold(fixture, root)
        assert hold(fixture, root)["timer_held"]
        assert activate(fixture, root)["timer_active"]
    else:
        assert hold(fixture, root)["timer_held"]
        with pytest.raises(ValueError, match="UNCONFIRMED"):
            activate(fixture, root)
        assert activate(fixture, root)["timer_active"]
    assert fixture["backend"]["calls"].count(action) == 1


@pytest.mark.parametrize("action", ["disable", "bootout", "enable", "bootstrap"])
def test_ambiguous_absence_of_effect_never_authorizes_another_dispatch(
    fixture: dict[str, Any], action: str
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    fixture["backend"]["failure"] = (action, "before")
    if action in {"disable", "bootout"}:
        with pytest.raises(ValueError):
            hold(fixture, root)
        with pytest.raises(ValueError, match="UNCONFIRMED"):
            hold(fixture, root)
    else:
        assert hold(fixture, root)["timer_held"]
        with pytest.raises(ValueError):
            activate(fixture, root)
        with pytest.raises(ValueError, match="UNCONFIRMED"):
            activate(fixture, root)
    assert fixture["backend"]["calls"].count(action) == 1


@pytest.mark.parametrize("when", ["initial", "after_completion"])
@pytest.mark.parametrize("case", ["disabled", "absent"])
def test_manually_stopped_timer_is_not_adopted_or_restarted(
    fixture: dict[str, Any], when: str, case: str
) -> None:
    root = None
    if when == "after_completion":
        fixture["backend"]["pid"] = None
        root = prepare(fixture)
        hold(fixture, root)
        activate(fixture, root)
    before = list(fixture["backend"]["calls"])
    fixture["backend"]["disabled" if case == "disabled" else "registered"] = (
        case == "disabled"
    )
    with pytest.raises(ValueError, match="MANUALLY_STOPPED"):
        prepare(fixture)
    if root:
        with pytest.raises(ValueError, match="MANUALLY_STOPPED"):
            activate(fixture, root)
    assert fixture["backend"]["calls"] == before


def test_lost_atomic_plist_reply_reuses_verified_target_without_second_write(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    hold(fixture, root)
    original = task.replace
    calls: list[str] = []

    def lost(path: Path, old: bytes, new: bytes) -> None:
        calls.append("replace")
        original(path, old, new)
        raise ValueError("ASC_INSTALL_EGRESS_TASK_WRITE_UNCONFIRMED")

    monkeypatch.setattr(task, "replace", lost)
    with pytest.raises(ValueError, match="WRITE_UNCONFIRMED"):
        activate(fixture, root)
    assert activate(fixture, root)["timer_active"]
    assert calls == ["replace"]


@pytest.mark.parametrize("mode", [0o700, 0o750, 0o755])
def test_shared_launch_agents_permissions_are_preserved(
    fixture: dict[str, Any], mode: int
) -> None:
    directory = fixture["definition"].parent
    directory.chmod(mode)
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    hold(fixture, root)
    assert activate(fixture, root)["timer_active"]
    assert stat.S_IMODE(directory.stat().st_mode) == mode
    assert stat.S_IMODE(fixture["definition"].stat().st_mode) == 0o600


@pytest.mark.parametrize("mode", [0o770, 0o775, 0o777])
def test_writable_shared_directory_is_rejected_before_replacement(
    fixture: dict[str, Any], mode: int
) -> None:
    path = fixture["definition"]
    original = path.read_bytes()
    path.parent.chmod(mode)
    with pytest.raises(ValueError, match="TASK_DIRECTORY_UNSAFE"):
        task.replace(path, original, b"must-not-be-written")
    assert path.read_bytes() == original
    assert stat.S_IMODE(path.parent.stat().st_mode) == mode


def test_other_owner_directory_is_rejected_before_replacement(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = fixture["definition"]
    original = path.read_bytes()
    owner = os.getuid()
    monkeypatch.setattr(task.os, "getuid", lambda: owner + 1)
    with pytest.raises(ValueError, match="TASK_DIRECTORY_UNSAFE"):
        task.replace(path, original, b"must-not-be-written")
    assert path.read_bytes() == original


def test_private_package_directory_remains_private(tmp_path: Path) -> None:
    root = tmp_path / "private-package"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    with pytest.raises(ValueError, match="PRIVATE_OWNED_ARTIFACT_REQUIRED"):
        task.packages.synchronize(root)


def test_foreign_task_directory_is_not_written(fixture: dict[str, Any]) -> None:
    original = fixture["definition"].read_bytes()
    path = fixture["source"] / fixture["definition"].name
    path.write_bytes(original)
    with pytest.raises(ValueError, match="TASK_DIRECTORY_UNSAFE"):
        task.replace(path, original, b"must-not-be-written")
    assert path.read_bytes() == original


def test_symlink_task_directory_is_not_written(
    fixture: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "linked-agents"
    directory.symlink_to(fixture["definition"].parent, target_is_directory=True)
    path = directory / fixture["definition"].name
    original = path.read_bytes()
    monkeypatch.setattr(task.cycle.binding, "agents_directory", lambda: directory)
    with pytest.raises(ValueError, match="TASK_DIRECTORY_UNSAFE"):
        task.replace(path, original, b"must-not-be-written")
    assert path.read_bytes() == original


def test_failed_directory_sync_resumes_without_second_plist_write(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture["backend"]["pid"] = None
    path = fixture["definition"]
    path.parent.chmod(0o755)
    root = prepare(fixture)
    hold(fixture, root)
    directory = path.parent.stat()
    original_sync, original_replace = os.fsync, os.replace
    writes: list[str] = []
    synchronizations: list[str] = []

    def synchronize(descriptor: int) -> None:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) == (directory.st_dev, directory.st_ino):
            synchronizations.append("parent")
            if len(synchronizations) == 1:
                raise OSError("fixture directory sync failure")
        original_sync(descriptor)

    def rename(source: Path, destination: Path) -> None:
        if destination == path:
            writes.append("plist")
        original_replace(source, destination)

    monkeypatch.setattr(task.os, "fsync", synchronize)
    monkeypatch.setattr(task.os, "replace", rename)
    with pytest.raises(OSError, match="fixture directory sync failure"):
        activate(fixture, root)
    assert task.state(root)["phase"] == "WRITING"
    assert fixture["backend"]["calls"] == ["disable", "bootout"]
    assert activate(fixture, root)["timer_active"]
    assert writes == ["plist"]
    assert synchronizations == ["parent", "parent"]


@pytest.mark.parametrize("cancel", [False, True])
def test_replacement_after_completed_older_generation_keeps_previous_proof(
    fixture: dict[str, Any],
    cancel: bool,
) -> None:
    fixture["backend"]["pid"] = None
    first = prepare(fixture)
    prepared_target = (first / "target.plist").read_bytes()
    hold(fixture, first)
    (restore if cancel else activate)(fixture, first)
    first_target = fixture["definition"].read_bytes()
    binding_root = fixture["path"].parent.parent
    previous, value = task.cycle.binding.current(binding_root)
    assert value is not None
    later = {**value, "binding": {**value["binding"], "configuration_sha256": "f" * 64}}
    task.cycle.binding.select(binding_root, later, previous)
    generation = task.digest(json.dumps(later, sort_keys=True).encode())
    fixture["path"] = binding_root / ("generation-" + generation) / "binding.json"
    second = prepare(fixture)
    assert second != first and (second / "source.plist").read_bytes() == first_target
    assert task.read_intent(second, fixture["client"])[0]["previous"] == first.name
    hold(fixture, second)
    assert activate(fixture, second)["timer_active"]
    assert (first / "target.plist").read_bytes() == prepared_target


@pytest.mark.parametrize(
    "case",
    ["source", "capsule", "metadata", "revoke", "active_pid_changed", "runs_changed"],
)
def test_drift_or_revoke_never_boots_out_a_process(
    fixture: dict[str, Any], case: str
) -> None:
    root = prepare(fixture)
    if case == "source":
        fixture["definition"].write_bytes(fixture["definition"].read_bytes() + b" ")
    elif case == "capsule":
        intent, _, _, _ = task.read_intent(root, fixture["client"])
        (Path(intent["capsule"]) / "asc_host_egress_cycle.py").write_bytes(b"changed")
    elif case == "metadata":
        fixture["backend"]["definition"]["StartInterval"] = 1
    elif case == "revoke":
        fixture["describe"].side_effect = ValueError(
            "ASC_INSTALL_EGRESS_APPROVAL_REVOKED"
        )
    else:
        assert hold(fixture, root)["code"].endswith("DRAINING")
        fixture["backend"]["pid" if case == "active_pid_changed" else "runs"] += 1
    with pytest.raises(ValueError):
        hold(fixture, root)
    assert "bootout" not in fixture["backend"]["calls"]


def test_live_delivery_blocks_removal_and_is_never_terminated(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    pending = [True]
    monkeypatch.setattr(task.cycle, "pending", lambda *_: pending[0])
    with pytest.raises(ValueError, match="DELIVERY_PENDING"):
        hold(fixture, root)
    assert fixture["backend"]["calls"] == ["disable"]
    pending[0] = False
    assert hold(fixture, root)["timer_held"]
    assert fixture["backend"]["calls"] == ["disable", "bootout"]


def test_busy_public_guard_waits_for_confirmed_current_process(
    fixture: dict[str, Any],
) -> None:
    root = prepare(fixture)
    fixture["describe"].side_effect = ValueError(
        "ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS"
    )
    assert hold(fixture, root)["code"] == "ASC_INSTALL_EGRESS_TASK_WAITING_FOR_OPERATOR"
    assert not fixture["backend"]["calls"]
    fixture["describe"].side_effect = None
    fixture["backend"]["pid"] = None
    assert hold(fixture, root)["timer_held"]


def test_binding_rediscovery_uses_verified_own_source_after_transfer(
    fixture: dict[str, Any],
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    hold(fixture, root)
    activate(fixture, root)
    before = fixture["definition"].read_bytes()
    binding = task.cycle.binding
    exported = fixture["receipt"]["binding"]
    rebound = binding.prepare(
        exported,
        fixture["client"],
        fixture["receipt"]["installation_id"],
        fixture["receipt"]["provider_image_id"],
    )
    assert rebound == fixture["receipt"]
    assert fixture["definition"].read_bytes() == before


def test_ready_requires_a_cycle_after_activation_not_old_success(
    fixture: dict[str, Any],
) -> None:
    assert task.cycle.run(fixture["path"], fixture["client"])["phase"] == "COMPLETE"
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    hold(fixture, root)
    activate(fixture, root)
    with pytest.raises(ValueError, match="CYCLE_UNCONFIRMED"):
        task.ready(root, fixture["client"], fixture["launchd"], wait_seconds=0)
    assert task.cycle.run(fixture["path"], fixture["client"])["phase"] == "COMPLETE"
    assert task.ready(root, fixture["client"], fixture["launchd"], wait_seconds=0)[
        "egress_cycle_verified"
    ]


@pytest.mark.parametrize(
    "case", ["stale", "generation", "blocked", "delivery", "manual_stop"]
)
def test_ready_cannot_mask_an_unready_or_manually_stopped_task(
    fixture: dict[str, Any], case: str
) -> None:
    fixture["backend"]["pid"] = None
    root = prepare(fixture)
    hold(fixture, root)
    activate(fixture, root)
    observed = task.cycle.run(fixture["path"], fixture["client"])
    if case == "manual_stop":
        fixture["backend"]["disabled"] = True
    else:
        observed[
            {
                "stale": "checked_at",
                "generation": "generation",
                "blocked": "phase",
                "delivery": "delivery_succeeded",
            }[case]
        ] = {
            "stale": 1,
            "generation": "f" * 64,
            "blocked": "BLOCKED",
            "delivery": False,
        }[
            case
        ]
        task.artifacts.save(
            fixture["client"].cache
            / ("egress-cycle-" + fixture["receipt"]["installation_id"])
            / "status.json",
            observed,
        )
    with pytest.raises(ValueError, match="CYCLE_UNCONFIRMED|MANUALLY_STOPPED"):
        task.ready(root, fixture["client"], fixture["launchd"], wait_seconds=0)
