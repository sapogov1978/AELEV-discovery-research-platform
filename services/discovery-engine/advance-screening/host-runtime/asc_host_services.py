"""Register only this installation's unprivileged native user service."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, cast

LABEL = "com.aelev.advance-screening.qwen3"
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def require_stopped(config: dict[str, Any], root: Path) -> None:
    """Reject live or auto-startable predecessors, including ambiguous queries."""
    system = config["host"]["system"]
    path = service_path(system)
    if (
        path is not None
        and (path.exists() or path.is_symlink())
        and not owned(path, system, root)
    ):
        raise ValueError("REFUSING_FOREIGN_USER_SERVICE")
    if system == "Darwin":
        domain = f"gui/{user_id()}"
        result = subprocess.run(
            ["launchctl", "print", domain + "/" + LABEL],
            capture_output=True,
            timeout=10,
        )
        if result.returncode == 0:
            raise ValueError("ASC_NATIVE_RUNTIME_UPDATE_REQUIRES_QUIESCENCE")
        if (
            result.returncode != 113
            or ('Could not find service "' + LABEL + '"').encode() not in result.stderr
        ):
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        result = subprocess.run(
            ["launchctl", "print", domain], capture_output=True, timeout=10
        )
        if result.returncode:
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
    elif system == "Linux":
        result = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                "aelev-asc-qwen3.service",
                "--no-pager",
                "--property=LoadState,ActiveState,UnitFileState",
            ],
            capture_output=True,
            timeout=10,
        )
        lines = result.stdout.decode().splitlines()
        if any(re.fullmatch(r"[A-Za-z]+=[a-z-]*", line) is None for line in lines):
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        state = dict(line.split("=", 1) for line in lines)
        if (
            len(lines) != 3
            or set(state) != {"LoadState", "ActiveState", "UnitFileState"}
            or result.returncode not in {0, 4}
        ):
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        if not (
            state
            == {
                "LoadState": "not-found",
                "ActiveState": "inactive",
                "UnitFileState": "",
            }
            or result.returncode == 0
            and state
            == {
                "LoadState": "loaded",
                "ActiveState": "inactive",
                "UnitFileState": "disabled",
            }
        ):
            raise ValueError("ASC_NATIVE_RUNTIME_UPDATE_REQUIRES_QUIESCENCE")
    elif system == "Windows":
        # Enumeration distinguishes absence from a localized missing-task error.
        script = (
            "$ErrorActionPreference='Stop'; "
            "$tasks=@(Get-ScheduledTask -TaskPath '\\' -ErrorAction Stop | "
            f"Where-Object {{$_.TaskName -eq '{LABEL}'}}); "
            "if ($tasks.Count -eq 0) { @{present=$false} | ConvertTo-Json -Compress } "
            "elseif ($tasks.Count -eq 1) { $t=$tasks[0]; "
            "@{present=$true; enabled=[bool]$t.Settings.Enabled; "
            "state=[string]$t.State; "
            "xml=(Export-ScheduledTask -TaskName $t.TaskName -TaskPath '\\' "
            "-ErrorAction Stop)} | ConvertTo-Json -Compress } "
            "else { throw 'AMBIGUOUS' }"
        )
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=20,
        )
        if result.returncode:
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        value: Any = json.loads(result.stdout)
        if type(value) is not dict:
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        state = cast(dict[str, Any], value)
        if set(state) == {"present"} and state["present"] is False:
            return
        if (
            set(state) != {"present", "enabled", "state", "xml"}
            or state["present"] is not True
            or type(state["enabled"]) is not bool
        ):
            raise ValueError("ASC_NATIVE_SERVICE_OBSERVATION_UNCONFIRMED")
        if not owned_task(state["xml"], root):
            raise ValueError("REFUSING_FOREIGN_USER_TASK")
        if state["enabled"] or state["state"] != "Disabled":
            raise ValueError("ASC_NATIVE_RUNTIME_UPDATE_REQUIRES_QUIESCENCE")
    else:
        raise ValueError("SERVICE_OS_INVALID")


def task_document(command: list[str], root: Path, user: str) -> bytes:
    """An interactive limited user task, not a privileged system task."""
    ET.register_namespace("", TASK_NS)
    task = ET.Element("{" + TASK_NS + "}Task", {"version": "1.2"})

    def node(parent: ET.Element, name: str, text: str | None = None) -> ET.Element:
        value = ET.SubElement(parent, "{" + TASK_NS + "}" + name)
        value.text = text
        return value

    info = node(task, "RegistrationInfo")
    node(info, "Description", f"AELEV owner=advance-screening root={root}")
    trigger = node(node(task, "Triggers"), "LogonTrigger")
    node(trigger, "Enabled", "true")
    node(trigger, "UserId", user)
    principal = node(node(task, "Principals"), "Principal")
    principal.set("id", "Author")
    node(principal, "UserId", user)
    node(principal, "LogonType", "InteractiveToken")
    node(principal, "RunLevel", "LeastPrivilege")
    settings = node(task, "Settings")
    node(settings, "MultipleInstancesPolicy", "IgnoreNew")
    node(settings, "ExecutionTimeLimit", "PT0S")
    node(settings, "Enabled", "true")
    action = node(task, "Actions")
    action.set("Context", "Author")
    execute = node(action, "Exec")
    node(execute, "Command", command[0])
    node(execute, "Arguments", subprocess.list2cmdline(command[1:]))
    result = ET.tostring(task, encoding="utf-16", xml_declaration=True)
    if not isinstance(result, bytes):
        raise ValueError("WINDOWS_TASK_ENCODING_INVALID")
    return result


def user_id() -> int:
    if sys.platform == "win32":
        raise ValueError("POSIX_USER_ID_REQUIRED")
    return os.getuid()


def owned_task(xml: str, root: Path) -> bool:
    try:
        description = ET.fromstring(xml).find(
            "m:RegistrationInfo/m:Description", {"m": TASK_NS}
        )
        return (
            description is not None
            and description.text == f"AELEV owner=advance-screening root={root}"
        )
    except ET.ParseError:
        return False


def service_path(system: str) -> Path | None:
    if system == "Darwin":
        return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    if system == "Linux":
        return (
            Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
            / "systemd/user/aelev-asc-qwen3.service"
        )
    return None


def arguments(config: dict[str, Any], root: Path) -> list[str]:
    return [
        config["python"],
        str(Path(config["bundle"]) / "asc_host_runtime.py"),
        "--root",
        str(root),
    ]


def document(system: str, command: list[str], root: Path) -> bytes:
    if any(any(character in item for character in "\n\r\x00") for item in command):
        raise ValueError("SERVICE_ARGUMENT_INVALID")
    if system == "Darwin":
        return plistlib.dumps(
            {
                "Label": LABEL,
                "ProgramArguments": command,
                "RunAtLoad": True,
                "KeepAlive": True,
                "ThrottleInterval": 30,
                "WorkingDirectory": str(root),
                "EnvironmentVariables": {"PYTHONDONTWRITEBYTECODE": "1"},
                "StandardOutPath": str(root / "supervisor.log"),
                "StandardErrorPath": str(root / "supervisor-error.log"),
            }
        )
    if system == "Linux":
        escaped = " ".join(
            '"'
            + item.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            + '"'
            for item in command
        )
        return (
            f"# AELEV owner=advance-screening root={root}\n"
            "[Unit]\nDescription=Advance Screening Qwen3 runtime\n"
            f"[Service]\nExecStart={escaped}\nRestart=on-failure\nRestartSec=30\n"
            "NoNewPrivileges=true\nUMask=0077\n"
            "Environment=PYTHONDONTWRITEBYTECODE=1\n[Install]\nWantedBy=default.target\n"
        ).encode()
    raise ValueError("SERVICE_OS_INVALID")


def owned(path: Path, system: str, root: Path) -> bool:
    if path.is_symlink():
        return False
    if system == "Darwin":
        data = plistlib.loads(path.read_bytes())
        return bool(
            data.get("Label") == LABEL and data.get("WorkingDirectory") == str(root)
        )
    return path.read_text().startswith(f"# AELEV owner=advance-screening root={root}\n")


def execute(command: list[str], allow_missing: bool = False) -> None:
    result = subprocess.run(command, capture_output=True, timeout=60)
    if result.returncode and not allow_missing:
        raise RuntimeError("USER_SERVICE_COMMAND_FAILED:" + command[0])


def bootstrap(target: str, path: Path) -> None:
    """A successful bootout may precede removal from launchd's registration."""
    for delay in (0, 2, 5):
        if delay:
            time.sleep(delay)
        result = subprocess.run(
            ["launchctl", "bootstrap", target, str(path)],
            capture_output=True,
            timeout=60,
        )
        if result.returncode == 0:
            return
        if result.returncode != 5:
            raise RuntimeError("USER_SERVICE_BOOTSTRAP_REJECTED")
    raise RuntimeError("USER_SERVICE_BOOTSTRAP_IO_ERROR")


def start(config: dict[str, Any], root: Path) -> None:
    # Starting is not permission to kill a previous runtime or training job.
    import asc_host_installation_state as installation_state

    operation = installation_state.selected(root)
    if operation is not None and installation_state.phase(operation) != "EXPORTED":
        raise ValueError("ASC_NATIVE_CONFIGURATION_NOT_APPLIED")
    require_stopped(config, root)
    system = config["host"]["system"]
    command = arguments(config, root)
    path = service_path(system)
    if path is not None:
        if path.exists() and not owned(path, system, root):
            raise ValueError("REFUSING_FOREIGN_USER_SERVICE")
        path.parent.mkdir(parents=True, exist_ok=True)
        if system == "Darwin":
            target = f"gui/{user_id()}"
            path.write_bytes(document(system, command, root))
            path.chmod(0o600)
            execute(["launchctl", "enable", target + "/" + LABEL])
            bootstrap(target, path)
        else:
            path.write_bytes(document(system, command, root))
            path.chmod(0o600)
            execute(["systemctl", "--user", "daemon-reload"])
            execute(["systemctl", "--user", "enable", "--now", path.name])
        return
    task = LABEL
    result = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", task, "/XML"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode == 0:
        if not owned_task(result.stdout, root):
            raise ValueError("REFUSING_FOREIGN_USER_TASK")
        execute(["schtasks.exe", "/Delete", "/TN", task, "/F"])
    user = subprocess.run(
        ["whoami"], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()
    task_file = root / "user-task.xml"
    task_file.write_bytes(task_document(command, root, user))
    execute(["schtasks.exe", "/Create", "/TN", task, "/XML", str(task_file)])
    execute(["schtasks.exe", "/Run", "/TN", task])


def stop(config: dict[str, Any], root: Path) -> None:
    system = config["host"]["system"]
    path = service_path(system)
    if path is not None:
        if not path.exists() or not owned(path, system, root):
            raise ValueError("OWN_USER_SERVICE_NOT_FOUND")
        if system == "Darwin":
            target = f"gui/{user_id()}/{LABEL}"
            execute(["launchctl", "disable", target])
            execute(["launchctl", "bootout", target], allow_missing=True)
        else:
            execute(["systemctl", "--user", "disable", "--now", path.name])
        return
    result = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", LABEL, "/XML"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if not owned_task(result.stdout, root):
        raise ValueError("REFUSING_FOREIGN_USER_TASK")
    execute(["schtasks.exe", "/Change", "/TN", LABEL, "/DISABLE"])
    execute(["schtasks.exe", "/End", "/TN", LABEL], allow_missing=True)
