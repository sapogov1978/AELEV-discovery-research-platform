"""Journal the owner's first native Metal service transfer, never queue control."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_install as installer
import asc_host_installation_state as configuration
import asc_host_learning as learning
import asc_host_model_observation as observation
import asc_host_runtime as runtime
import asc_host_services as services

from advance_screening import installation_model_bootstrap as bootstrap

PHASES = {
    "PREPARED",
    "DISABLE_INTENT",
    "DISABLED",
    "BOOTOUT_INTENT",
    "STOPPING",
    "STOPPED",
    "CONFIGURED",
    "START_INTENT",
    "STARTED",
}


def require(value: bool) -> None:
    if not value:
        raise ValueError("ASC_NATIVE_MODEL_TRANSFER_UNCONFIRMED")


class Launchd:
    """Exact native label only; mutating IPC is not killed by a timeout."""

    def __init__(self) -> None:
        require(sys.platform == "darwin")
        self.domain = f"gui/{services.user_id()}"
        self.target = self.domain + "/" + services.LABEL

    def command(
        self, *args: str, read_only: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["/bin/launchctl", *args],
            capture_output=True,
            timeout=10 if read_only else None,
            env=artifacts.child_environment(),
        )

    def disabled(self) -> bool:
        result = self.command("print-disabled", self.domain)
        require(result.returncode == 0 and len(result.stdout) <= 1048576)
        text = result.stdout.decode()
        require(
            text.strip().startswith("disabled services = {")
            and text.strip().endswith("}")
        )
        rows = [
            line.strip()
            for line in text.splitlines()
            if '"' + services.LABEL + '"' in line
        ]
        require(len(rows) <= 1)
        if not rows:
            return False
        found = re.fullmatch(
            '"' + re.escape(services.LABEL) + r'"\s*=>\s*(true|false|enabled|disabled)',
            rows[0],
        )
        require(found is not None)
        assert found is not None
        return found[1] in {"true", "disabled"}

    def absent(self) -> bool:
        result = self.command("print", self.target)
        require(len(result.stdout) <= 131072 and len(result.stderr) <= 8192)
        if result.returncode == 0:
            return False
        require(
            result.returncode == 113
            and ('Could not find service "' + services.LABEL + '"').encode()
            in result.stderr
        )
        require(self.command("print", self.domain).returncode == 0)
        return True

    def disable(self) -> None:
        result = self.command("disable", self.target, read_only=False)
        require(result.returncode == 0 or self.disabled())

    def bootout(self) -> None:
        result = self.command("bootout", self.target, read_only=False)
        require(result.returncode == 0 or self.absent())


def writers(value: dict[str, Any], installation_id: str) -> None:
    require(
        set(value)
        == {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "request_sha256",
            "stopped",
            "runtime_switched",
            "queue_resumed",
        }
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("installation_id") == installation_id
        and value.get("code") == "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED"
        and value.get("runtime_switched") is False
        and value.get("queue_resumed") is False
        and re.fullmatch(r"[a-f0-9]{64}", str(value.get("request_sha256"))) is not None
        and type(value.get("stopped")) is dict
        and set(value["stopped"]) == {"api", "trainer"}
        and all(
            re.fullmatch(r"[a-f0-9]{64}", str(v)) is not None
            for v in value["stopped"].values()
        )
    )


def child(source: dict[str, Any], pid: int) -> int:
    result = subprocess.run(
        ["/usr/bin/pgrep", "-P", str(pid)], capture_output=True, timeout=10
    )
    require(result.returncode == 0 and len(result.stdout) <= 256)
    values = result.stdout.decode().split()
    require(
        len(values) == 1 and re.fullmatch(r"[1-9][0-9]{0,9}", values[0]) is not None
    )
    result = subprocess.run(
        ["/bin/ps", "-p", values[0], "-o", "command="], capture_output=True, timeout=10
    )
    require(
        result.returncode == 0
        and len(result.stdout) <= 16384
        and result.stdout.decode().strip() == " ".join(runtime.command(source))
    )
    return int(values[0])


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def closed(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return False
    except ConnectionRefusedError:
        return True


def source(root: Path) -> dict[str, Any] | None:
    operation = configuration.selected(root)
    if operation is None:
        return None
    path = operation / "model-transfer.json"
    if not path.exists() and not path.is_symlink():
        return None
    value = configuration.object_value(json.loads(artifacts.read_private(path)))
    return bootstrap.source(value["source"], current=False)


def preflight(root: Path, installation_id: str) -> None:
    """Prove the complete prepared native connection before any writer stop."""
    root = artifacts.owner_root(root, read_only=True)
    operation = configuration.selected(root)
    require(operation is not None)
    assert operation is not None
    record, before, after = configuration.load(operation, root)
    require(before is not None and "native" in record)
    assert before is not None
    old, candidate = (
        configuration.object_value(json.loads(v)) for v in (before, after)
    )
    invitation_raw = artifacts.read_private(operation / "native-invitation.json")
    invitation = configuration.object_value(json.loads(invitation_raw))
    require(
        candidate.get("native_compute") is True
        and not old.get("native_compute")
        and invitation.get("installation_id") == installation_id
        and configuration.current(root) in (before, after)
        and configuration.key(root, candidate) == record["key"]
        and all(
            old.get(k) == candidate.get(k)
            for k in (
                "model_digest",
                "binary_digest",
                "adapter_digest",
                "port",
                "api_key",
            )
        )
    )
    configuration.validate(root, candidate, installer.verify_bundle)
    configuration.validate_native(root, candidate, invitation_raw)


def started(root: Path) -> bool:
    operation = configuration.selected(root)
    if operation is None:
        return False
    state = configuration.object_value(
        json.loads(artifacts.read_private(operation / "model-transfer-state.json"))
    )
    return (
        set(state) == {"intent_sha256", "phase"}
        and state["phase"] == "STARTED"
        and state["intent_sha256"]
        == artifacts.digest(operation / "model-transfer.json")
    )


def transfer(
    root: Path,
    installation_id: str,
    deployment_sha256: str,
    proof: dict[str, Any],
    expected_source: dict[str, Any],
    *,
    launchd: Launchd | None = None,
) -> dict[str, Any]:
    """Caller has freshly verified stopped writers through the container gate."""
    writers(proof, installation_id)
    require(re.fullmatch(r"[a-f0-9]{64}", deployment_sha256) is not None)
    root = artifacts.owner_root(root, read_only=True)
    actor = launchd or Launchd()
    with artifacts.instance_lock(root, "install.lock"):
        operation = configuration.selected(root)
        require(operation is not None)
        assert operation is not None
        config_record, before, after = configuration.load(operation, root)
        require(before is not None and "native" in config_record)
        assert before is not None
        previous, candidate = (
            configuration.object_value(json.loads(v)) for v in (before, after)
        )
        invitation = configuration.object_value(
            json.loads(artifacts.read_private(operation / "native-invitation.json"))
        )
        require(
            candidate.get("native_compute") is True
            and not previous.get("native_compute")
            and invitation["installation_id"] == installation_id
        )
        intent_path = operation / "model-transfer.json"
        state_path = operation / "model-transfer-state.json"
        if not intent_path.exists() and not intent_path.is_symlink():
            observed = observation.observe(root)
            require(bootstrap.scope(observed) == bootstrap.scope(expected_source))
            require(not actor.disabled())
            path = services.service_path("Darwin")
            require(path is not None)
            assert path is not None
            definition = artifacts.read_private(path)
            configuration.immutable(operation / "model-transfer.plist", definition)
            intent = {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": installation_id,
                "deployment_sha256": deployment_sha256,
                "generation": operation.name,
                "source": observed,
                "writers_sha256": configuration.sha(configuration.encoded(proof)),
                "definition_sha256": configuration.sha(definition),
                "child_pid": child(previous, observed["supervisor_pid"]),
            }
            configuration.immutable(intent_path, configuration.encoded(intent))
        intent = configuration.object_value(
            json.loads(artifacts.read_private(intent_path))
        )
        require(
            set(intent)
            == {
                "owner",
                "schema_version",
                "installation_id",
                "deployment_sha256",
                "generation",
                "source",
                "writers_sha256",
                "definition_sha256",
                "child_pid",
            }
            and intent["owner"] == "advance-screening"
            and type(intent["schema_version"]) is int
            and intent["schema_version"] == 1
            and intent["installation_id"] == installation_id
            and intent["deployment_sha256"] == deployment_sha256
            and intent["generation"] == operation.name
            and intent["writers_sha256"]
            == configuration.sha(configuration.encoded(proof))
            and type(intent["child_pid"]) is int
            and 0 < intent["child_pid"] < 2**31
        )
        observed = bootstrap.source(intent["source"], current=False)
        require(
            observed["source_config_sha256"] == configuration.sha(before)
            and observed["target_config_sha256"] == configuration.sha(after)
            and bootstrap.scope(observed) == bootstrap.scope(expected_source)
            and configuration.sha(
                artifacts.read_private(operation / "model-transfer.plist")
            )
            == intent["definition_sha256"]
        )
        identity = configuration.sha(artifacts.read_private(intent_path))

        def advance(name: str) -> None:
            require(name in PHASES)
            artifacts.save(state_path, {"intent_sha256": identity, "phase": name})
            configuration.synchronize(operation)

        if not state_path.exists() and not state_path.is_symlink():
            advance("PREPARED")
        state = configuration.object_value(
            json.loads(artifacts.read_private(state_path))
        )
        require(
            set(state) == {"intent_sha256", "phase"}
            and state["intent_sha256"] == identity
            and state["phase"] in PHASES
        )
        phase = state["phase"]
        if phase in {
            "PREPARED",
            "DISABLE_INTENT",
            "DISABLED",
            "BOOTOUT_INTENT",
            "STOPPING",
        }:
            require(configuration.current(root) == before)
            path = services.service_path("Darwin")
            require(path is not None)
            assert path is not None
            require(
                configuration.sha(artifacts.read_private(path))
                == intent["definition_sha256"]
            )
        if phase == "PREPARED":
            require(
                bootstrap.scope(observation.observe(root)) == bootstrap.scope(observed)
                and not actor.disabled()
            )
            advance("DISABLE_INTENT")
            actor.disable()
            require(actor.disabled())
            advance("DISABLED")
            phase = "DISABLED"
        elif phase == "DISABLE_INTENT":
            # Never dispatch an ambiguous old mutation again.
            require(actor.disabled())
            advance("DISABLED")
            phase = "DISABLED"
        if phase == "DISABLED":
            require(
                actor.disabled()
                and observation.registered(root, previous)[0]
                == observed["supervisor_pid"]
            )
            advance("BOOTOUT_INTENT")
            actor.bootout()
            phase = "BOOTOUT_INTENT"
        if phase == "BOOTOUT_INTENT":
            # launchctl may acknowledge before removing the registration.
            # Observe the same operation; never issue another bootout.
            require(actor.disabled())
            if not actor.absent():
                deadline = time.monotonic() + 45
                while not actor.absent():
                    require(actor.disabled() and time.monotonic() < deadline)
                    time.sleep(0.2)
            require(actor.disabled() and actor.absent())
            advance("STOPPING")
            phase = "STOPPING"
        if phase == "STOPPING":
            deadline = time.monotonic() + 45
            while True:
                require(actor.disabled() and actor.absent())
                status = configuration.object_value(
                    json.loads(artifacts.read_private(root / "status.json"))
                )
                require(
                    status.get("owner") == "advance-screening"
                    and status.get("model_digest") == observed["model_sha256"]
                    and status.get("engine_digest") == observed["engine_sha256"]
                    and status.get("adapter_digest") == observed["adapter_sha256"]
                    and status.get("run_id") == observed["run_id"]
                    and status.get("supervisor_pid") == observed["supervisor_pid"]
                )
                if (
                    status.get("state") == "STOPPED"
                    and gone(observed["supervisor_pid"])
                    and gone(intent["child_pid"])
                    and closed(observed["backend_port"])
                ):
                    try:
                        with artifacts.instance_lock(root, "runtime.lock"):
                            require(learning.pending(root) is None)
                        break
                    except BlockingIOError:
                        pass
                require(time.monotonic() < deadline)
                time.sleep(0.2)
            advance("STOPPED")
            phase = "STOPPED"
        if phase == "STOPPED":
            require(actor.disabled() and actor.absent())
            require(configuration.current(root) in (before, after))
            path = services.service_path("Darwin")
            require(path is not None)
            assert path is not None
            require(
                configuration.sha(artifacts.read_private(path))
                == intent["definition_sha256"]
            )
            installer.apply_prepared(root, no_start=True, quiet=True)
            advance("CONFIGURED")
            phase = "CONFIGURED"
        require(
            configuration.current(root) == after
            and configuration.phase(operation) == "EXPORTED"
        )
        if phase == "CONFIGURED":
            require(actor.disabled() and actor.absent())
            advance("START_INTENT")
            services.start(candidate, root)
            phase = "START_INTENT"
        if phase == "START_INTENT":
            require(not actor.disabled())
            deadline = time.monotonic() + 20
            while True:
                require(not actor.absent())
                try:
                    observation.registered(root, candidate)
                    break
                except ValueError:
                    require(time.monotonic() < deadline)
                    time.sleep(0.2)
            advance("STARTED")
        require(not actor.disabled())
        observation.registered(root, candidate)
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation_id,
            "code": "ASC_NATIVE_MODEL_STARTED_PREFLIGHT_REQUIRED",
            "generation": operation.name,
            "runtime_started": True,
            "installation_ready": False,
            "queue_resumed": False,
        }
