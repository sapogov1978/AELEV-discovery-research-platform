"""Observe the exact old Metal job before authorizing first-transfer stops."""

from __future__ import annotations

import json
import plistlib
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_installation_state as configuration
import asc_host_runtime as runtime
import asc_host_services as services

from advance_screening import installation_model_bootstrap as bootstrap


def registered(root: Path, config: dict[str, Any]) -> tuple[int, str]:
    """Read both the private definition and the live launchd registration."""
    path = services.service_path("Darwin")
    bootstrap.require(path is not None)
    assert path is not None
    raw = artifacts.read_private(path)
    arguments = services.arguments(config, root)
    bootstrap.require(
        plistlib.loads(raw)
        == plistlib.loads(services.document("Darwin", arguments, root))
    )
    target = f"gui/{services.user_id()}/{services.LABEL}"
    result = subprocess.run(
        ["launchctl", "print", target], capture_output=True, timeout=10
    )
    bootstrap.require(result.returncode == 0 and len(result.stdout) <= 131072)
    value = result.stdout.decode()

    def one(name: str) -> str:
        matches = re.findall(r"^\t" + re.escape(name) + r" = ([^\r\n]+)$", value, re.M)
        bootstrap.require(len(matches) == 1)
        return matches[0]

    bootstrap.require(
        one("path") == str(path)
        and one("state") == "running"
        and one("program") == arguments[0]
        and one("working directory") == str(root)
    )
    blocks = re.findall(r"^\targuments = \{\n((?:\t\t[^\r\n]+\n)+)\t\}$", value, re.M)
    bootstrap.require(
        len(blocks) == 1
        and [line.removeprefix("\t\t") for line in blocks[0].splitlines()] == arguments
    )
    pid = one("pid")
    bootstrap.require(re.fullmatch(r"[1-9][0-9]{0,9}", pid) is not None)
    return int(pid), configuration.sha(raw)


def observe(root: Path) -> dict[str, Any]:
    """No installation, network configuration, inference, stop or key export."""
    root = artifacts.owner_root(root, read_only=True)
    operation = configuration.selected(root)
    bootstrap.require(operation is not None)
    assert operation is not None
    record, before, after = configuration.load(operation, root)
    bootstrap.require(
        before is not None
        and configuration.phase(operation) == "PREPARED"
        and configuration.current(root) == before
    )
    assert before is not None
    source, target = (
        configuration.object_value(json.loads(raw)) for raw in (before, after)
    )
    bootstrap.require(
        source.get("owner") == target.get("owner") == "advance-screening"
        and type(source.get("schema_version")) is int
        and source["schema_version"] == target.get("schema_version") == 1
        and source.get("host", {}).get("system") == "Darwin"
        and source.get("selection", {}).get("backend") == "metal"
        and target.get("host", {}).get("system") == "Darwin"
        and target.get("selection", {}).get("backend") == "metal"
        and not source.get("native_compute")
        and all(
            source.get(k) == target.get(k)
            for k in (
                "model_digest",
                "binary_digest",
                "adapter_digest",
                "port",
                "api_key",
            )
        )
    )
    key = configuration.key(root, source)
    bootstrap.require(key == record["key"])
    registered_before = registered(root, source)
    status = configuration.object_value(
        json.loads(artifacts.read_private(root / "status.json"))
    )
    bootstrap.fresh(status.get("updated_at"))
    bootstrap.require(
        status.get("owner") == "advance-screening"
        and status.get("state") == "READY"
        and status.get("backend") == "metal"
        and type(status.get("supervisor_pid")) is int
        and status["supervisor_pid"] == registered_before[0]
        and status.get("model_digest") == source["model_digest"]
        and status.get("engine_digest") == source["binary_digest"]
        and status.get("adapter_digest") == source.get("adapter_digest")
    )
    bootstrap.require(runtime.ready(source))
    latest = configuration.object_value(
        json.loads(artifacts.read_private(root / "status.json"))
    )
    bootstrap.fresh(latest.get("updated_at"))
    bootstrap.require(
        all(
            status.get(k) == latest.get(k)
            for k in (
                "owner",
                "state",
                "backend",
                "supervisor_pid",
                "run_id",
                "model_digest",
                "engine_digest",
                "adapter_digest",
            )
        )
        and configuration.current(root) == before
        and configuration.key(root, source) == key
        and registered(root, source) == registered_before
    )
    return bootstrap.source(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "source_config_sha256": configuration.sha(before),
            "target_config_sha256": configuration.sha(after),
            "model_sha256": source["model_digest"],
            "engine_sha256": source["binary_digest"],
            "adapter_sha256": source.get("adapter_digest"),
            "run_id": status["run_id"],
            "supervisor_pid": status["supervisor_pid"],
            "backend_port": source["port"],
            "observed_at": datetime.now(UTC).isoformat(),
            "state": "READY",
        }
    )
