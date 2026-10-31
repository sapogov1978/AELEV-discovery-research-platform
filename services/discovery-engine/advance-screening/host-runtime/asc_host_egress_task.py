"""Durably replace only the existing approved client's launchd action."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_egress as delivery
import asc_host_egress_cycle as cycle
import asc_host_egress_package as packages
from asc_host_recovery import RecoveryOperator, publish, require

HOST_MODULES = (
    "asc_host_artifacts",
    "asc_host_recovery",
    "asc_host_egress",
    "asc_host_egress_binding",
    "asc_host_egress_package",
    "asc_host_egress_cycle",
)
LaunchRunner = Callable[[list[str], bool], subprocess.CompletedProcess[bytes]]


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def execute(args: list[str], read_only: bool) -> subprocess.CompletedProcess[bytes]:
    # Do not terminate a mutating launchctl observer halfway through its IPC.
    if read_only:
        return subprocess.run(
            ["/bin/launchctl", *args],
            capture_output=True,
            check=False,
            timeout=10,
            env=artifacts.child_environment(),
        )
    return subprocess.run(
        ["/bin/launchctl", *args],
        capture_output=True,
        check=False,
        env=artifacts.child_environment(),
    )


class Launchd:
    def __init__(self, runner: LaunchRunner | None = None) -> None:
        require(
            runner is not None or sys.platform == "darwin",
            "ASC_INSTALL_EGRESS_LEGACY_TASK_OS_UNSUPPORTED",
        )
        self.runner, self.domain = runner or execute, "gui/" + str(os.getuid())

    def target(self, label: str) -> str:
        require(
            re.fullmatch(r"com\.aelev\.egress-renewal\.[a-f0-9]{16}", label)
            is not None,
            "ASC_INSTALL_EGRESS_TASK_SCOPE_INVALID",
        )
        return self.domain + "/" + label

    def observe(
        self, label: str, path: Path, definition: dict[str, Any]
    ) -> dict[str, Any]:
        target = self.target(label)
        status = self.runner(["print-disabled", self.domain], True)
        require(
            status.returncode == 0 and len(status.stdout) <= 1048576,
            "ASC_INSTALL_EGRESS_TASK_OBSERVATION_UNCONFIRMED",
        )
        disabled = status.stdout.decode()
        require(
            disabled.strip().startswith("disabled services = {")
            and disabled.strip().endswith("}"),
            "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID",
        )
        matches = [
            line.strip() for line in disabled.splitlines() if '"' + label + '"' in line
        ]
        require(len(matches) <= 1, "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID")
        off = False
        if matches:
            found = re.fullmatch(
                '"' + re.escape(label) + r'"\s*=>\s*(true|false|enabled|disabled)',
                matches[0],
            )
            require(found is not None, "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID")
            assert found is not None
            off = found[1] in {"true", "disabled"}
        status = self.runner(["print", target], True)
        require(
            len(status.stdout) <= 1048576 and len(status.stderr) <= 8192,
            "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID",
        )
        if status.returncode:
            require(
                status.returncode == 113
                and ('Could not find service "' + label + '"').encode()
                in status.stderr,
                "ASC_INSTALL_EGRESS_TASK_OBSERVATION_UNCONFIRMED",
            )
            return {
                "registered": False,
                "disabled": off,
                "pid": None,
                "runs": None,
                "idle": True,
            }
        fields: dict[str, str] = {}
        args: list[str] = []
        in_arguments = False
        seen_arguments = False
        for line in status.stdout.decode().splitlines():
            if in_arguments:
                if line == "\t}":
                    in_arguments = False
                else:
                    require(
                        line.startswith("\t\t"),
                        "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID",
                    )
                    args.append(line[2:])
            elif line == "\targuments = {":
                require(
                    not seen_arguments, "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID"
                )
                seen_arguments, in_arguments = True, True
            elif (
                line.startswith("\t") and not line.startswith("\t\t") and " = " in line
            ):
                key, value = line[1:].split(" = ", 1)
                if key in {
                    "path",
                    "type",
                    "state",
                    "program",
                    "pid",
                    "runs",
                    "run interval",
                }:
                    require(
                        key not in fields, "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID"
                    )
                    fields[key] = value
        require(
            not in_arguments
            and seen_arguments
            and args == definition["ProgramArguments"]
            and fields.get("path") == str(path)
            and fields.get("type") == "LaunchAgent"
            and fields.get("program") == args[0]
            and fields.get("run interval")
            == str(definition["StartInterval"]) + " seconds"
            and re.fullmatch(r"[0-9]{1,18}", fields.get("runs", "")) is not None,
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        pid = fields.get("pid")
        require(
            pid is None or re.fullmatch(r"[1-9][0-9]{0,9}", pid) is not None,
            "ASC_INSTALL_EGRESS_TASK_OBSERVATION_INVALID",
        )
        return {
            "registered": True,
            "disabled": off,
            "pid": int(pid) if pid else None,
            "runs": int(fields["runs"]),
            "idle": pid is None and fields.get("state") in {"not running", "waiting"},
        }

    def change(self, action: str, label: str, path: Path) -> None:
        require(
            action in {"disable", "enable", "bootout", "bootstrap"},
            "ASC_INSTALL_EGRESS_TASK_SCOPE_INVALID",
        )
        args = (
            [action, self.domain, str(path)]
            if action == "bootstrap"
            else [action, self.target(label)]
        )
        result = self.runner(args, False)
        require(result.returncode == 0, "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED")


def capsule(client: RecoveryOperator, installation: str) -> tuple[Path, str]:
    """Freeze this installer's own minimal closure, not a second implementation."""
    content: dict[str, bytes] = {}
    for name in HOST_MODULES:
        module = sys.modules[name]
        path = Path(module.__file__ or "")
        require(path.name == name + ".py", "ASC_INSTALL_EGRESS_TASK_CODE_INVALID")
        content[path.name] = delivery.read(path, 65536)
    for module_name in ("advance_screening", "advance_screening.installation_scope"):
        module = sys.modules[module_name]
        path = Path(module.__file__ or "")
        content["src/advance_screening/" + path.name] = delivery.read(path, 65536)
    value = {
        **cycle.owner(client, installation),
        "files": {n: digest(raw) for n, raw in content.items()},
    }
    raw = json.dumps(value, sort_keys=True).encode()
    identifier = digest(raw)
    root = client.cache / ("egress-runtime-" + identifier)
    if not root.exists():
        root.mkdir(mode=0o700)
    artifacts.check_private(root, directory=True)
    for directory in (root / "src", root / "src/advance_screening"):
        if not directory.exists():
            directory.mkdir(mode=0o700)
        artifacts.check_private(directory, directory=True)
    for name, data in content.items():
        publish(root / name, data)
    for directory in (root / "src/advance_screening", root / "src", root, client.cache):
        packages.synchronize(directory)
    publish(root / "release.json", raw)
    packages.synchronize(root)
    verify_capsule(root, identifier, client, installation)
    return root, identifier


def verify_capsule(
    root: Path, identifier: str, client: RecoveryOperator, installation: str
) -> None:
    require(
        root == client.cache / ("egress-runtime-" + identifier),
        "ASC_INSTALL_EGRESS_TASK_CODE_INVALID",
    )
    artifacts.check_private(root, directory=True)
    raw = delivery.read(root / "release.json", 8192)
    value = delivery.object_value(json.loads(raw))
    require(
        digest(raw) == identifier
        and set(value) == {*cycle.owner(client, installation), "files"}
        and all(
            value.get(k) == v for k, v in cycle.owner(client, installation).items()
        ),
        "ASC_INSTALL_EGRESS_TASK_CODE_CHANGED",
    )
    expected = {n + ".py" for n in HOST_MODULES} | {
        "src/advance_screening/__init__.py",
        "src/advance_screening/installation_scope.py",
    }
    files = delivery.object_value(value["files"])
    require(set(files) == expected, "ASC_INSTALL_EGRESS_TASK_CODE_CHANGED")
    for name in expected:
        require(
            digest(delivery.read(root / name, 65536)) == files[name],
            "ASC_INSTALL_EGRESS_TASK_CODE_CHANGED",
        )
    # Only verified interrupted prefixes may remain; -B prevents bytecode.
    for directory, content in (
        (
            root,
            {
                **{
                    n + ".py": delivery.read(root / (n + ".py"), 65536)
                    for n in HOST_MODULES
                },
                "release.json": raw,
                "src": b"",
            },
        ),
        (root / "src", {"advance_screening": b""}),
        (
            root / "src/advance_screening",
            {
                n: delivery.read(root / "src/advance_screening" / n, 65536)
                for n in ("__init__.py", "installation_scope.py")
            },
        ),
    ):
        artifacts.check_private(directory, directory=True)
        packages.entries(directory, content, complete=True)


def read_intent(
    root: Path, client: RecoveryOperator
) -> tuple[dict[str, Any], bytes, bytes, dict[str, Any]]:
    artifacts.check_private(root, directory=True)
    raw = delivery.read(root / "intent.json", 8192)
    intent = delivery.object_value(json.loads(raw))
    require(
        root.name == "operation-" + digest(raw),
        "ASC_INSTALL_EGRESS_TASK_INTENT_CHANGED",
    )
    value, generation = cycle.load(Path(intent["binding"]), client)
    installation = value["installation_id"]
    require(
        json.loads(delivery.read(root.parent / "owner.json", 8192))
        == cycle.owner(client, installation),
        "ASC_INSTALL_EGRESS_TASK_FOREIGN_STATE",
    )
    require(
        root.parent == client.cache / ("egress-task-" + installation)
        and intent["binding_sha256"] == generation
        and set(intent)
        == {
            *cycle.owner(client, installation),
            "binding",
            "binding_sha256",
            "capsule",
            "capsule_sha256",
            "source_sha256",
            "target_sha256",
            "previous",
        }
        and all(
            intent.get(k) == v for k, v in cycle.owner(client, installation).items()
        ),
        "ASC_INSTALL_EGRESS_TASK_INTENT_CHANGED",
    )
    source, target = delivery.read(root / "source.plist", 65536), delivery.read(
        root / "target.plist", 65536
    )
    require(
        digest(source) == intent["source_sha256"]
        and digest(target) == intent["target_sha256"],
        "ASC_INSTALL_EGRESS_TASK_INTENT_CHANGED",
    )
    verify_capsule(
        Path(intent["capsule"]), intent["capsule_sha256"], client, installation
    )
    old, new = definition(source), definition(target)
    wanted = [
        value["plan"]["provider_python"],
        "-B",
        str(Path(intent["capsule"]) / "asc_host_egress_cycle.py"),
        "--binding",
        str(intent["binding"]),
        "--endpoint",
        client.endpoint,
        "--cache",
        str(client.cache),
        "--docker",
        client.docker,
    ]
    require(
        new["ProgramArguments"] == wanted
        and all(
            old.get(k) == new.get(k)
            for k in set(old) | set(new)
            if k != "ProgramArguments"
        )
        and old["Label"]
        == definition(
            base64.b64decode(value["source_task"]["definition_base64"], validate=True)
        )["Label"],
        "ASC_INSTALL_EGRESS_TASK_INTENT_CHANGED",
    )
    return intent, source, target, value


def selected(root: Path) -> Path | None:
    path = root / "current.json"
    if not path.exists() and not path.is_symlink():
        return None
    pointer = delivery.object_value(json.loads(delivery.read(path, 8192)))
    require(
        set(pointer) == {"operation"}
        and re.fullmatch(r"[a-f0-9]{64}", pointer["operation"]) is not None,
        "ASC_INSTALL_EGRESS_TASK_INTENT_CHANGED",
    )
    return root / ("operation-" + pointer["operation"])


def source_evidence(
    client: RecoveryOperator, installation: str
) -> tuple[Path, bytes, dict[str, Any], bytes] | None:
    """Recognize our already-transferred action, not a foreign wrapper command."""
    root = client.cache / ("egress-task-" + installation)
    if not root.exists() and not root.is_symlink():
        return None
    artifacts.check_private(root, directory=True)
    require(
        json.loads(delivery.read(root / "owner.json", 8192))
        == cycle.owner(client, installation),
        "ASC_INSTALL_EGRESS_TASK_FOREIGN_STATE",
    )
    operation = selected(root)
    if operation is None:
        return None
    _, source, target, value = read_intent(operation, client)
    phase = state(operation)["phase"]
    path = Path(value["source_task"]["path"])
    actual = delivery.read(path, 65536)
    expected = (
        (source, target)
        if phase == "WRITING"
        else (
            (target,) if phase in {"ENABLING", "BOOTSTRAPPING", "ACTIVE"} else (source,)
        )
    )
    require(
        path == cycle.binding.agents_directory() / path.name and actual in expected,
        "ASC_INSTALL_EGRESS_TASK_CHANGED",
    )
    original = base64.b64decode(
        value["source_task"]["definition_base64"], validate=True
    )
    return path, original, definition(original), actual


def state(root: Path) -> dict[str, Any]:
    value = delivery.object_value(json.loads(delivery.read(root / "state.json", 8192)))
    require(
        set(value)
        == {"intent_sha256", "phase", "held_runs", "held_pid", "activation_started_at"}
        and value["intent_sha256"] == digest(delivery.read(root / "intent.json", 8192))
        and value["phase"]
        in {
            "PREPARED",
            "DISABLING",
            "DRAINING",
            "UNREGISTERING",
            "HELD",
            "WRITING",
            "ENABLING",
            "BOOTSTRAPPING",
            "ACTIVE",
            "SOURCE_ENABLING",
            "SOURCE_BOOTSTRAPPING",
            "SOURCE_RESTORED",
        },
        "ASC_INSTALL_EGRESS_TASK_STATE_CHANGED",
    )
    require(
        (
            value["held_runs"] is None
            or type(value["held_runs"]) is int
            and value["held_runs"] >= 0
        )
        and (
            value["held_pid"] is None
            or type(value["held_pid"]) is int
            and value["held_pid"] > 0
        ),
        "ASC_INSTALL_EGRESS_TASK_STATE_CHANGED",
    )
    started = value["activation_started_at"]
    require(
        started is None
        or isinstance(started, int | float)
        and not isinstance(started, bool)
        and math.isfinite(started)
        and started > 0,
        "ASC_INSTALL_EGRESS_TASK_STATE_CHANGED",
    )
    return value


def save(root: Path, value: dict[str, Any], phase: str) -> None:
    artifacts.save(root / "state.json", {**value, "phase": phase})
    packages.synchronize(root)


def definition(raw: bytes) -> dict[str, Any]:
    value = delivery.object_value(plistlib.loads(raw))
    require(
        set(value)
        <= {
            "Label",
            "ProgramArguments",
            "StartInterval",
            "RunAtLoad",
            "ProcessType",
            "StandardOutPath",
            "StandardErrorPath",
            "EnvironmentVariables",
            "WorkingDirectory",
            "ThrottleInterval",
        }
        and type(value.get("StartInterval")) is int
        and 1 <= value["StartInterval"] <= 86400
        and value.get("RunAtLoad") is True
        and type(value.get("ProgramArguments")) is list
        and all(
            isinstance(a, str) and not any(ord(c) < 32 for c in a)
            for a in value["ProgramArguments"]
        ),
        "ASC_INSTALL_EGRESS_TASK_DEFINITION_INVALID",
    )
    return value


def prepare(path: Path, client: RecoveryOperator, launchd: Launchd) -> Path:
    value, generation = cycle.load(path, client)
    installation = value["installation_id"]
    cycle.guard(value, client)
    code, code_hash = capsule(client, installation)
    root = client.cache / ("egress-task-" + installation)
    if not root.exists():
        root.mkdir(mode=0o700)
    artifacts.check_private(root, directory=True)
    require(
        (root / "owner.json").exists() or not any(root.iterdir()),
        "ASC_INSTALL_EGRESS_TASK_FOREIGN_STATE",
    )
    publish(
        root / "owner.json",
        json.dumps(cycle.owner(client, installation), sort_keys=True).encode(),
    )
    previous = selected(root)
    if previous is not None:
        old, old_source, old_target, _ = read_intent(previous, client)
        old_state = state(previous)
        if old["binding_sha256"] == generation and old["capsule_sha256"] == code_hash:
            require(
                not old_state["phase"].startswith("SOURCE_"),
                "ASC_INSTALL_EGRESS_TASK_OPERATION_CANCELLED",
            )
            if old_state["phase"] == "ACTIVE":
                confirm(previous, client, launchd)
            return previous
        require(
            old_state["phase"] in {"ACTIVE", "SOURCE_RESTORED"},
            "ASC_INSTALL_EGRESS_TASK_PREVIOUS_OPERATION_PENDING",
        )
        if old_state["phase"] == "SOURCE_RESTORED":
            confirm_source(previous, client, launchd)
            original = old_source
        else:
            confirm(previous, client, launchd)
            original = old_target
    else:
        original = base64.b64decode(
            value["source_task"]["definition_base64"], validate=True
        )
    source = Path(value["source_task"]["path"])
    require(
        source == cycle.binding.agents_directory() / source.name
        and delivery.read(source, 65536) == original,
        "ASC_INSTALL_EGRESS_TASK_CHANGED",
    )
    current = definition(original)
    original_metadata = definition(
        base64.b64decode(value["source_task"]["definition_base64"], validate=True)
    )
    require(
        {k: v for k, v in current.items() if k != "ProgramArguments"}
        == {k: v for k, v in original_metadata.items() if k != "ProgramArguments"},
        "ASC_INSTALL_EGRESS_TASK_DEFINITION_CHANGED",
    )
    observed = launchd.observe(current["Label"], source, current)
    require(
        observed["registered"] and not observed["disabled"],
        "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED",
    )
    wanted = {
        **current,
        "ProgramArguments": [
            value["plan"]["provider_python"],
            "-B",
            str(code / "asc_host_egress_cycle.py"),
            "--binding",
            str(path),
            "--endpoint",
            client.endpoint,
            "--cache",
            str(client.cache),
            "--docker",
            client.docker,
        ],
    }
    target = plistlib.dumps(wanted)
    intent = {
        **cycle.owner(client, installation),
        "binding": str(path),
        "binding_sha256": generation,
        "capsule": str(code),
        "capsule_sha256": code_hash,
        "source_sha256": digest(original),
        "target_sha256": digest(target),
        "previous": previous.name if previous else None,
    }
    raw = json.dumps(intent, sort_keys=True).encode()
    operation = root / ("operation-" + digest(raw))
    if not operation.exists():
        operation.mkdir(mode=0o700)
    artifacts.check_private(operation, directory=True)
    publish(operation / "source.plist", original)
    publish(operation / "target.plist", target)
    packages.synchronize(operation)
    publish(operation / "intent.json", raw)
    packages.synchronize(operation)
    if not (operation / "state.json").exists():
        artifacts.save(
            operation / "state.json",
            {
                "intent_sha256": digest(raw),
                "phase": "PREPARED",
                "held_runs": None,
                "held_pid": None,
                "activation_started_at": None,
            },
        )
    state(operation)
    packages.synchronize(operation)
    packages.synchronize(root)
    artifacts.save(
        root / "current.json", {"operation": operation.name.removeprefix("operation-")}
    )
    packages.synchronize(root)
    packages.synchronize(client.cache)
    return operation


def no_delivery(value: dict[str, Any], client: RecoveryOperator) -> None:
    report = client.cache / ("egress-cycle-" + value["installation_id"]) / "status.json"
    previous = (
        delivery.object_value(json.loads(delivery.read(report, 8192)))
        if report.exists()
        else {}
    )
    if previous:
        require(
            all(
                previous.get(k) == v
                for k, v in cycle.owner(client, value["installation_id"]).items()
            ),
            "ASC_INSTALL_EGRESS_TASK_FOREIGN_STATE",
        )
    name = (
        client.project
        + "-asc-egress-delivery-"
        + value["installation_id"].replace("-", "")
    )
    require(
        not cycle.pending(
            value["plan"], client, name, previous.get("delivery_operation_sha256")
        ),
        "ASC_INSTALL_EGRESS_DELIVERY_PENDING",
    )


def result(value: dict[str, Any], phase: str) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": value["installation_id"],
        "code": "ASC_INSTALL_EGRESS_TASK_" + phase,
        "timer_held": phase == "HELD",
        "timer_active": phase in {"ACTIVE", "SOURCE_RESTORED"},
        "installation_ready": False,
        "queue_resumed": False,
    }


def hold(root: Path, client: RecoveryOperator, launchd: Launchd) -> dict[str, Any]:
    require(selected(root.parent) == root, "ASC_INSTALL_EGRESS_TASK_SELECTION_CHANGED")
    _, source, _, value = read_intent(root, client)
    original, path = definition(source), Path(value["source_task"]["path"])
    current = state(root)
    require(
        not current["phase"].startswith("SOURCE_"),
        "ASC_INSTALL_EGRESS_TASK_OPERATION_CANCELLED",
    )
    if current["phase"] in {"HELD", "WRITING", "ENABLING", "BOOTSTRAPPING", "ACTIVE"}:
        require(
            current["phase"] == "HELD", "ASC_INSTALL_EGRESS_TASK_ALREADY_ACTIVATING"
        )
        observed = launchd.observe(original["Label"], path, original)
        require(
            not observed["registered"]
            and observed["disabled"]
            and delivery.read(path, 65536) == source,
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        return result(value, "HELD")
    require(delivery.read(path, 65536) == source, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    observed = launchd.observe(original["Label"], path, original)
    disabling_now = False
    if current["phase"] == "PREPARED":
        require(
            observed["registered"] and not observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED",
        )
        try:
            cycle.guard(value, client)
        except ValueError as error:
            if (
                str(error) == "ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS"
                and observed["pid"] is not None
            ):
                return result(value, "WAITING_FOR_OPERATOR")
            raise
        save(root, current, "DISABLING")
        current = state(root)
        disabling_now = True
    if current["phase"] == "DISABLING":
        require(observed["registered"], "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED")
        if not observed["disabled"]:
            require(disabling_now, "ASC_INSTALL_EGRESS_TASK_DISABLE_UNCONFIRMED")
            launchd.change("disable", original["Label"], path)
            observed = launchd.observe(original["Label"], path, original)
        require(
            observed["registered"] and observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED",
        )
        current.update(held_runs=observed["runs"], held_pid=observed["pid"])
        save(root, current, "DRAINING")
        current = state(root)
    unregistering_now = False
    if current["phase"] == "DRAINING":
        require(
            observed["registered"]
            and observed["disabled"]
            and observed["runs"] == current["held_runs"]
            and observed["pid"] in (None, current["held_pid"]),
            "ASC_INSTALL_EGRESS_TASK_RELAUNCHED_WHILE_HELD",
        )
        if not observed["idle"]:
            return result(value, "DRAINING")
        cycle.guard(value, client)
        no_delivery(value, client)
        save(root, current, "UNREGISTERING")
        current = state(root)
        unregistering_now = True
    if current["phase"] == "UNREGISTERING":
        require(observed["disabled"], "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED")
        if observed["registered"]:
            require(unregistering_now, "ASC_INSTALL_EGRESS_TASK_BOOTOUT_UNCONFIRMED")
            require(
                observed["idle"] and observed["runs"] == current["held_runs"],
                "ASC_INSTALL_EGRESS_TASK_STILL_RUNNING",
            )
            launchd.change("bootout", original["Label"], path)
            observed = launchd.observe(original["Label"], path, original)
        require(
            not observed["registered"] and observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED",
        )
        save(root, current, "HELD")
    return result(value, "HELD")


@contextmanager
def task_directory(path: Path) -> Generator[int]:
    """The user's shared LaunchAgents directory is not a private key store."""
    directory = cycle.binding.agents_directory()
    require(
        path.parent == directory
        and not any(
            p.is_symlink() or p.is_junction() for p in (directory, *directory.parents)
        ),
        "ASC_INSTALL_EGRESS_TASK_DIRECTORY_UNSAFE",
    )
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o022,
            "ASC_INSTALL_EGRESS_TASK_DIRECTORY_UNSAFE",
        )
        yield descriptor
    finally:
        os.close(descriptor)


def replace(path: Path, old: bytes, new: bytes) -> None:
    with task_directory(path) as directory:
        require(delivery.read(path, 65536) == old, "ASC_INSTALL_EGRESS_TASK_CHANGED")
        descriptor, name = tempfile.mkstemp(prefix=".asc-egress-task-", dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(new)
                stream.flush()
                os.fsync(stream.fileno())
            artifacts.private(temporary)
            require(
                delivery.read(path, 65536) == old, "ASC_INSTALL_EGRESS_TASK_CHANGED"
            )
            os.replace(temporary, path)
            os.fsync(directory)
        finally:
            temporary.unlink(missing_ok=True)


def activate(root: Path, client: RecoveryOperator, launchd: Launchd) -> dict[str, Any]:
    require(selected(root.parent) == root, "ASC_INSTALL_EGRESS_TASK_SELECTION_CHANGED")
    _, source, target, value = read_intent(root, client)
    original, wanted = definition(source), definition(target)
    path = Path(value["source_task"]["path"])
    current = state(root)
    if current["phase"] == "ACTIVE":
        return confirm(root, client, launchd)
    require(
        current["phase"] in {"HELD", "WRITING", "ENABLING", "BOOTSTRAPPING"},
        "ASC_INSTALL_EGRESS_TASK_NOT_HELD",
    )
    cycle.guard(value, client)
    no_delivery(value, client)
    actual = delivery.read(path, 65536)
    observed = launchd.observe(
        original["Label"], path, original if actual == source else wanted
    )
    if current["phase"] == "HELD":
        require(
            actual == source and not observed["registered"] and observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        save(root, current, "WRITING")
        current = state(root)
    enabling_now = False
    if current["phase"] == "WRITING":
        require(
            not observed["registered"] and observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        if actual == source:
            replace(path, source, target)
        else:
            require(actual == target, "ASC_INSTALL_EGRESS_TASK_CHANGED")
            # A lost reply may follow rename but precede its directory fsync.
            with task_directory(path) as directory:
                os.fsync(directory)
        require(delivery.read(path, 65536) == target, "ASC_INSTALL_EGRESS_TASK_CHANGED")
        save(root, current, "ENABLING")
        current = state(root)
        enabling_now = True
    require(delivery.read(path, 65536) == target, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    bootstrapping_now = False
    if current["phase"] == "ENABLING":
        if observed["disabled"]:
            require(enabling_now, "ASC_INSTALL_EGRESS_TASK_ENABLE_UNCONFIRMED")
            launchd.change("enable", wanted["Label"], path)
        observed = launchd.observe(wanted["Label"], path, wanted)
        require(not observed["disabled"], "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED")
        current["activation_started_at"] = time.time()
        save(root, current, "BOOTSTRAPPING")
        current = state(root)
        bootstrapping_now = True
    if current["phase"] == "BOOTSTRAPPING":
        require(not observed["disabled"], "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED")
        if not observed["registered"]:
            require(bootstrapping_now, "ASC_INSTALL_EGRESS_TASK_BOOTSTRAP_UNCONFIRMED")
            launchd.change("bootstrap", wanted["Label"], path)
        observed = launchd.observe(wanted["Label"], path, wanted)
        require(
            observed["registered"] and not observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED",
        )
        save(root, current, "ACTIVE")
    return result(value, "ACTIVE")


def confirm(root: Path, client: RecoveryOperator, launchd: Launchd) -> dict[str, Any]:
    require(selected(root.parent) == root, "ASC_INSTALL_EGRESS_TASK_SELECTION_CHANGED")
    _, _, target, value = read_intent(root, client)
    require(state(root)["phase"] == "ACTIVE", "ASC_INSTALL_EGRESS_TASK_NOT_ACTIVE")
    path, wanted = Path(value["source_task"]["path"]), definition(target)
    require(delivery.read(path, 65536) == target, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    observed = launchd.observe(wanted["Label"], path, wanted)
    require(
        observed["registered"] and not observed["disabled"],
        "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED",
    )
    return result(value, "ACTIVE")


def confirm_source(
    root: Path, client: RecoveryOperator, launchd: Launchd
) -> dict[str, Any]:
    """Confirm cancellation without resurrecting a subsequently stopped task."""
    require(selected(root.parent) == root, "ASC_INSTALL_EGRESS_TASK_SELECTION_CHANGED")
    _, source, _, value = read_intent(root, client)
    require(
        state(root)["phase"] == "SOURCE_RESTORED",
        "ASC_INSTALL_EGRESS_TASK_SOURCE_NOT_RESTORED",
    )
    path, original = Path(value["source_task"]["path"]), definition(source)
    require(delivery.read(path, 65536) == source, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    observed = launchd.observe(original["Label"], path, original)
    require(
        observed["registered"] and not observed["disabled"],
        "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED",
    )
    return result(value, "SOURCE_RESTORED")


def restore_source(
    root: Path, client: RecoveryOperator, launchd: Launchd
) -> dict[str, Any]:
    """Cancel only our confirmed hold; never undo an activated replacement.

    Persist each launchd intent first. A lost acknowledgement is reconciled
    from positive registration evidence, never by redispatching the action.
    The original plist, approval, credentials and provider journal are unchanged.
    """
    require(selected(root.parent) == root, "ASC_INSTALL_EGRESS_TASK_SELECTION_CHANGED")
    _, source, _, value = read_intent(root, client)
    current = state(root)
    if current["phase"] == "SOURCE_RESTORED":
        return confirm_source(root, client, launchd)
    require(
        current["phase"] in {"HELD", "SOURCE_ENABLING", "SOURCE_BOOTSTRAPPING"},
        "ASC_INSTALL_EGRESS_TASK_SOURCE_NOT_HELD",
    )
    cycle.guard(value, client)
    no_delivery(value, client)
    path, original = Path(value["source_task"]["path"]), definition(source)
    require(delivery.read(path, 65536) == source, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    observed = launchd.observe(original["Label"], path, original)
    enabling_now = False
    if current["phase"] == "HELD":
        require(
            not observed["registered"] and observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        save(root, current, "SOURCE_ENABLING")
        current = state(root)
        enabling_now = True
    bootstrapping_now = False
    if current["phase"] == "SOURCE_ENABLING":
        require(
            not observed["registered"],
            "ASC_INSTALL_EGRESS_TASK_REGISTRATION_CHANGED",
        )
        if observed["disabled"]:
            require(enabling_now, "ASC_INSTALL_EGRESS_TASK_ENABLE_UNCONFIRMED")
            launchd.change("enable", original["Label"], path)
        observed = launchd.observe(original["Label"], path, original)
        require(
            not observed["disabled"] and not observed["registered"],
            "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED",
        )
        save(root, current, "SOURCE_BOOTSTRAPPING")
        current = state(root)
        bootstrapping_now = True
    if current["phase"] == "SOURCE_BOOTSTRAPPING":
        require(not observed["disabled"], "ASC_INSTALL_EGRESS_TASK_MANUALLY_STOPPED")
        require(delivery.read(path, 65536) == source, "ASC_INSTALL_EGRESS_TASK_CHANGED")
        if not observed["registered"]:
            require(bootstrapping_now, "ASC_INSTALL_EGRESS_TASK_BOOTSTRAP_UNCONFIRMED")
            cycle.guard(value, client)
            launchd.change("bootstrap", original["Label"], path)
        observed = launchd.observe(original["Label"], path, original)
        require(
            observed["registered"] and not observed["disabled"],
            "ASC_INSTALL_EGRESS_TASK_CHANGE_UNCONFIRMED",
        )
        save(root, current, "SOURCE_RESTORED")
    return confirm_source(root, client, launchd)


def restore_main() -> None:
    """Restore the original timer only, without a deployment request or model."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-source", required=True, action="store_true")
    for name in ("endpoint", "daemon-id", "project", "installation-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    try:
        installation = args.installation_id
        require(
            str(uuid.UUID(installation)) == installation
            and uuid.UUID(installation).int != 0,
            "ASC_INSTALL_EGRESS_TASK_INSTALLATION_INVALID",
        )
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=args.daemon_id,
            project=args.project,
            cache=args.cache,
        )
        require(client.system == "Darwin", "ASC_INSTALL_EGRESS_TASK_HOST_UNSUPPORTED")
        require(
            client.command("info", "--format", "{{.ID}}").decode().strip()
            == client.daemon,
            "ASC_INSTALL_EGRESS_TASK_DAEMON_CHANGED",
        )
        with artifacts.instance_lock(client.cache, "control-installation.lock"):
            root = selected(client.cache / ("egress-task-" + installation))
            require(root is not None, "ASC_INSTALL_EGRESS_TASK_OPERATION_MISSING")
            assert root is not None
            answer = restore_source(root, client, Launchd())
    except (OSError, ValueError, KeyError, TypeError) as error:
        reason = str(error)
        if re.fullmatch(r"(?:ASC_INSTALL|EGRESS)_[A-Z0-9_]{1,96}", reason) is None:
            reason = "ASC_INSTALL_EGRESS_TASK_RESTORE_UNCONFIRMED"
        sys.stderr.write(json.dumps({"code": reason}) + "\n")
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(answer, sort_keys=True) + "\n")


def ready(
    root: Path, client: RecoveryOperator, launchd: Launchd, *, wait_seconds: float = 180
) -> dict[str, Any]:
    """Observe a fresh scheduled cycle after the caller releases its Docker lock."""
    intent, _, _, value = read_intent(root, client)
    started = state(root)["activation_started_at"]
    require(
        isinstance(started, int | float) and not isinstance(started, bool),
        "ASC_INSTALL_EGRESS_TASK_CYCLE_UNCONFIRMED",
    )
    report = client.cache / ("egress-cycle-" + value["installation_id"]) / "status.json"
    deadline = time.monotonic() + wait_seconds
    while True:
        answer = confirm(root, client, launchd)
        if report.exists():
            observed = delivery.object_value(json.loads(delivery.read(report, 8192)))
            require(
                all(
                    observed.get(k) == v
                    for k, v in cycle.owner(client, value["installation_id"]).items()
                ),
                "ASC_INSTALL_EGRESS_TASK_FOREIGN_STATE",
            )
            checked = observed.get("checked_at")
            if (
                observed.get("generation") == intent["binding_sha256"]
                and isinstance(checked, int | float)
                and not isinstance(checked, bool)
                and checked >= started
                and 0 <= time.time() - checked <= 120
                and observed.get("phase") == "COMPLETE"
                and observed.get("renewal_succeeded") is True
                and observed.get("delivery_succeeded") is True
            ):
                return {**answer, "egress_cycle_verified": True}
        require(
            time.monotonic() < deadline, "ASC_INSTALL_EGRESS_TASK_CYCLE_UNCONFIRMED"
        )
        time.sleep(0.5)


if __name__ == "__main__":
    restore_main()
