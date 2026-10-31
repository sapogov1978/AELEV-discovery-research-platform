"""Old model observations bind the prepared generation to the real native job."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_native_installation_state import installation, prepare

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_model_observation as observation  # noqa: E402
import asc_host_services as services  # noqa: E402

_REGISTERED = installation


@pytest.fixture
def fixture(
    installation: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    root, target = installation
    target["python"] = sys.executable
    source = {**target, "bundle": target["bundle"]}
    artifacts.save(root / "config.json", source)
    operation = prepare(root, target)
    path = root / "qwen.plist"
    arguments = services.arguments(source, root)
    path.write_bytes(services.document("Darwin", arguments, root))
    path.chmod(0o600)
    monkeypatch.setattr(services, "service_path", lambda _system: path)
    text = (
        "gui/502/test = {\n\tpath = "
        + str(path)
        + "\n\tstate = running\n\tprogram = "
        + arguments[0]
        + "\n\targuments = {\n"
        + "".join("\t\t" + a + "\n" for a in arguments)
        + "\t}\n\tworking directory = "
        + str(root)
        + "\n\tpid = 1234\n}\n"
    )
    registration = Mock(
        return_value=subprocess.CompletedProcess([], 0, text.encode(), b"")
    )
    monkeypatch.setattr(observation.subprocess, "run", registration)
    status = {
        "owner": "advance-screening",
        "state": "READY",
        "backend": "metal",
        "updated_at": datetime.now(UTC).isoformat(),
        "supervisor_pid": 1234,
        "run_id": str(uuid4()),
        "model_digest": source["model_digest"],
        "engine_digest": source["binary_digest"],
        "adapter_digest": None,
    }
    artifacts.save(root / "status.json", status)
    ready = Mock(return_value=True)
    monkeypatch.setattr(observation.runtime, "ready", ready)
    return dict(
        root=root,
        source=source,
        operation=operation,
        status=status,
        registration=registration,
        ready=ready,
        text=text,
        path=path,
    )


def test_observation_is_fresh_nonmutating_and_does_not_export_private_input(
    fixture: dict[str, Any],
) -> None:
    root = fixture["root"]
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    result = observation.observe(root)
    assert result["supervisor_pid"] == 1234
    assert result["run_id"] == fixture["status"]["run_id"]
    assert result["source_config_sha256"] == artifacts.digest(root / "config.json")
    assert result["target_config_sha256"] == artifacts.digest(
        fixture["operation"] / "target.json"
    )
    assert "api_key" not in result and "root" not in result and "binary" not in result
    assert {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()} == before
    fixture["ready"].assert_called_once_with(fixture["source"])
    assert fixture["registration"].call_count == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("state", "BLOCKED_MEMORY"),
        ("supervisor_pid", True),
        ("supervisor_pid", 1235),
        ("engine_digest", "f" * 64),
        ("adapter_digest", "a" * 64),
        ("updated_at", "2000-01-01T00:00:00+00:00"),
    ],
)
def test_status_alone_cannot_authorize_stops(
    fixture: dict[str, Any], field: str, value: Any
) -> None:
    artifacts.save(fixture["root"] / "status.json", {**fixture["status"], field: value})
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        observation.observe(fixture["root"])
    fixture["ready"].assert_not_called()


@pytest.mark.parametrize(
    "change", ["pid", "path", "program", "arguments", "duplicate", "failed"]
)
def test_live_registration_must_match_private_definition(
    fixture: dict[str, Any], change: str
) -> None:
    text = fixture["text"]
    text = {
        "pid": text.replace("pid = 1234", "pid = missing"),
        "path": text.replace("path = " + str(fixture["path"]), "path = /other"),
        "program": text.replace("program = ", "program = other"),
        "arguments": text.replace("\t\t--root", "\t\t--other"),
        "duplicate": text.replace("\tpid = 1234", "\tpid = 1234\n\tpid = 1234"),
        "failed": text,
    }[change]
    fixture["registration"].return_value = subprocess.CompletedProcess(
        [], 113 if change == "failed" else 0, text.encode(), b"untrusted diagnostic"
    )
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        observation.observe(fixture["root"])
    fixture["ready"].assert_not_called()


def test_backend_unavailable_and_late_pid_or_configuration_change_are_rejected(
    fixture: dict[str, Any],
) -> None:
    root = fixture["root"]
    fixture["ready"].return_value = False
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        observation.observe(root)

    def changed(_config: dict[str, Any]) -> bool:
        artifacts.save(
            root / "status.json", {**fixture["status"], "run_id": str(uuid4())}
        )
        return True

    fixture["ready"].side_effect = changed
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        observation.observe(root)
    artifacts.save(root / "status.json", fixture["status"])

    def drift(_config: dict[str, Any]) -> bool:
        config = json.loads((root / "config.json").read_bytes())
        artifacts.save(root / "config.json", {**config, "threads": 12})
        return True

    fixture["ready"].side_effect = drift
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        observation.observe(root)
