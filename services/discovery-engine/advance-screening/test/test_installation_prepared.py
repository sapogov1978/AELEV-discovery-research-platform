"""A completed preparation remains verifiable after old containers disappear."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_workflow import setup

from advance_screening import installation_prepare_cli, installation_prepared
from advance_screening import installation_workflow as workflow
from advance_screening.installation_files import atomic
from advance_screening.json_codec import encode


def test_frozen_configuration_needs_no_live_predecessors_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, docker, engine, root = setup(tmp_path, monkeypatch)
    original = workflow.run(request, "test-engine", root, docker=docker)
    before = {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    no_recapture = Mock(side_effect=AssertionError("old containers are gone"))
    monkeypatch.setattr(workflow, "capture", no_recapture)
    monkeypatch.setattr(installation_prepare_cli, "capture", no_recapture)
    count = len(engine.commands)
    result = installation_prepared.completed(request, docker, "test-engine", root)
    assert result == installation_prepared.completed(
        request, docker, "test-engine", root
    )
    assert result["configuration_path"] == original["configuration_path"]
    assert (
        result["configuration_manifest_sha256"]
        == original["configuration_manifest_sha256"]
    )
    assert all(
        result[k] is False
        for k in ("installation_ready", "runtime_started", "queue_resumed")
    )
    assert not no_recapture.called
    assert {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    } == before
    assert engine.dumps == engine.restorations == 1
    for argv in engine.commands[count:]:
        assert argv[0] not in {
            "start",
            "stop",
            "restart",
            "rm",
            "exec",
            "pull",
            "create",
        }
        assert argv[:2] != ["container", "inspect"]
        if argv[0] == "run":
            assert "verify" in argv and "seed" not in argv and "initialize" not in argv


@pytest.mark.parametrize(
    "name",
    [
        "control.compose.json",
        "model-release.json",
        "existing-bindings.json",
        "configuration-manifest.json",
    ],
)
def test_frozen_file_drift_is_not_repaired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    request, docker, _, root = setup(tmp_path, monkeypatch)
    prepared = workflow.run(request, "test-engine", root, docker=docker)
    path = root / prepared["configuration_path"] / name
    changed = b'{"changed":true}'
    atomic(path, changed)
    with pytest.raises((ValueError, KeyError)):
        installation_prepared.completed(request, docker, "test-engine", root)
    assert path.read_bytes() == changed


@pytest.mark.parametrize("defect", ["path", "selection", "phase-digest", "ready"])
def test_derived_receipt_cannot_replace_canonical_journal_or_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    request, docker, _, root = setup(tmp_path, monkeypatch)
    workflow.run(request, "test-engine", root, docker=docker)
    path = next(root.glob("existing-preparation/*/preparation-result.json"))
    value = json.loads(path.read_bytes())
    if defect == "path":
        value["configuration_path"] = "../../foreign"
    elif defect == "selection":
        value["selection_digest"] = "0" * 64
    elif defect == "phase-digest":
        value["stages"]["configuration"] = "0" * 64
    else:
        value["installation_ready"] = True
    atomic(path, encode(value))
    before = path.read_bytes()
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        installation_prepared.completed(request, docker, "test-engine", root)
    assert path.read_bytes() == before


def test_public_volume_drift_is_not_seeded_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, docker, engine, root = setup(tmp_path, monkeypatch)
    workflow.run(request, "test-engine", root, docker=docker)
    path = tmp_path / docker.resource_name("ui-public") / "runtime-config.json"
    atomic(path, b'{"changed":true}', 0o644)
    count = len(engine.commands)
    with pytest.raises(ValueError, match="CONFIGURATION_CHANGED"):
        installation_prepared.completed(request, docker, "test-engine", root)
    assert path.read_bytes() == b'{"changed":true}'
    assert not any("seed" in args for args in engine.commands[count:])


def test_torn_original_journal_is_not_a_complete_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, docker, _, root = setup(tmp_path, monkeypatch)
    prepared = workflow.run(request, "test-engine", root, docker=docker)
    journal = (
        root / prepared["configuration_path"]
    ).parent / "installation-history.jsonl"
    atomic(journal, journal.read_bytes()[:-1])
    with pytest.raises(ValueError, match="HISTORY_INVALID"):
        installation_prepared.completed(request, docker, "test-engine", root)


def test_old_helper_is_rejected_without_reinterpreting_old_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, docker, _, root = setup(tmp_path, monkeypatch)
    workflow.run(request, "test-engine", root, docker=docker)
    inspect = docker.inspect

    def old(kind: str, name: str) -> dict[str, Any] | None:
        value = inspect(kind, name)
        if kind == "image" and value:
            value["Config"]["Labels"].pop("io.aelev.asc.configuration-snapshot", None)
        return value

    monkeypatch.setattr(docker, "inspect", old)
    with pytest.raises(ValueError, match="HELPER_PROTOCOL_MISMATCH"):
        installation_prepared.completed(request, docker, "test-engine", root)
