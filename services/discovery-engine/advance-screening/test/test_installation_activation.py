"""The executable coordinator binds real child interfaces before any role action."""

from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture as plan_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture  # noqa: F401

from advance_screening import installation_activation as activation
from advance_screening.installation_client import reserve_root
from advance_screening.installation_handover import preserve
from advance_screening.installation_lifecycle import Lifecycle
from advance_screening.repository import HEAD, ROLES

_REGISTERED = lifecycle_fixture


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("lifecycle_fixture")
    docker = data["docker"]
    root = reserve_root(
        tmp_path / "operator", "installer-control", docker.installation_id
    )
    plan, inventory, _, _ = plan_fixture()
    public = plan.public()
    public["control"]["project"] = docker.project
    inventory["source_project"] = docker.project
    preparation = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": public,
        "inventory": inventory,
        "restore_image": "sha256:" + "c" * 64,
    }
    targets = {
        row["name"].removeprefix("/"): {
            "expected": {
                "id": row["container_id"],
                "image": row["image_id"],
                "project": docker.project,
                "service": "advance-screening-" + role,
                "config_hash": row["config_hash"],
            },
            "attempts": (0, 1, 3)[index % 3],
            "native_count": row["restart_count"],
            "policy_limit": max(0, 3 - (0, 1, 3)[index % 3]),
            "blocked": True,
            "code": "OPERATOR_SUSPENDED",
            "target_digest": "e" * 64,
        }
        for index, (role, row) in enumerate(sorted(data["old"].items()))
    }
    for row in inventory["containers"]:
        row["restart_count"] = data["old"][row["role"]]["restart_count"]
    handover = {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory": inventory,
        "image_id": "sha256:" + "c" * 64,
        "recovery": {
            "schema_version": 1,
            "daemon_id": "test-engine",
            "targets": targets,
        },
    }
    source = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": public,
        "handover": handover,
        "restore_image": "sha256:" + "c" * 64,
        "preparation": preparation,
    }
    config = {
        "images": dict.fromkeys(
            ("runtime", "installer", "ui", "sender"), "sha256:" + "c" * 64
        ),
        "configuration_path": "frozen",
        "preparation_sha256": "e" * 64,
    }
    original = copy.deepcopy(data["actor"].recipe)
    for service in original["services"].values():
        service["labels"].pop("io.aelev.deployment", None)
    directory = root / "frozen"
    directory.mkdir(mode=0o700)
    preserve(directory / "control.compose.json", original)
    preserve(
        directory / "existing-bindings.json", {"state_volumes": data["actor"].volumes}
    )
    stopped: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "code": "ASC_INSTALL_HANDOVER_QUIESCED_NOT_DEPLOYED",
        "stopped": {},
    }
    handover_root = root / "existing-handover" / activation.digest(handover)
    for role, row in data["old"].items():
        path = handover_root / role / "stopped.json"
        path.parent.mkdir(parents=True, mode=0o700)
        preserve(path, {k: v for k, v in row.items() if k != "config_hash"})
        stopped["stopped"][role] = hashlib.sha256(path.read_bytes()).hexdigest()
    preserve(handover_root / "result.json", stopped)
    database: dict[str, Any] = {
        "schema_head": HEAD,
        "tables": {},
        "process_control": [
            {
                "role": r,
                "desired_state": "PAUSED" if r == "worker" else "RUNNING",
                "revision": 2,
            }
            for r in sorted(ROLES)
        ],
    }
    cutover: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "code": "ASC_INSTALL_CUTOVER_SNAPSHOT_VERIFIED_NOT_DEPLOYED",
        "configuration_sha256": activation.digest(config),
        "preparation_sha256": config["preparation_sha256"],
        "handover_sha256": activation.digest(stopped),
        "runtime_switched": False,
        "queue_resumed": False,
        "database": database,
    }
    snapshot_path = (
        root / "cutover-snapshots" / activation.digest(source) / "result.json"
    )
    snapshot_path.parent.mkdir(parents=True, mode=0o700)
    preserve(snapshot_path, cutover)
    configured = Mock(return_value=config)
    snap = Mock(return_value=cutover)
    stopped_gate = Mock(return_value=stopped)
    monkeypatch.setattr(activation.prepared, "completed", configured)
    monkeypatch.setattr(activation.snapshot, "run", snap)
    monkeypatch.setattr(activation, "completed_handover", stopped_gate)
    model_calls: list[str] = []

    def probe(
        actor: Lifecycle, _plan: dict[str, Any], db: dict[str, Any], stage: str
    ) -> dict[str, Any]:
        assert actor is data["actors"][0] and db == database
        model_calls.append(stage)
        if stage == "quiesced":
            assert not any(r["State"]["Running"] for r in data["records"].values())
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED",
            "stage": stage,
            "database_sha256": activation.digest(db),
            "bundle_digest": "sha256:" + "f" * 64,
            "observed_at": datetime.now(UTC).isoformat(),
            "inference_requested": False,
            "model_connection_verified": False,
            "queue_resumed": False,
        }

    monkeypatch.setattr(activation, "probe", probe)

    def lifecycle(*args: Any) -> Lifecycle:
        result = Lifecycle(*args)
        data["actors"][0] = result
        return result

    monkeypatch.setattr(activation, "Lifecycle", lifecycle)
    migrator = Mock(return_value=b"")
    monkeypatch.setattr(activation, "oneshot", migrator)
    return {
        **data,
        "root": root,
        "document": {
            "owner": "advance-screening",
            "schema_version": 1,
            "preparation": preparation,
            "snapshot": source,
        },
        "configuration": configured,
        "snapshot": snap,
        "stopped_gate": stopped_gate,
        "migrator": migrator,
        "model_calls": model_calls,
    }


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return activation.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )


def test_chain_starts_one_release_retaining_sources_without_readiness_or_budget_claim(
    fixture: dict[str, Any],
) -> None:
    result = run(fixture)
    assert result["runtime_started"] is True and result["predecessors_retained"] is True
    assert (
        result["recovery_transferred"] is False
        and result["installation_ready"] is False
        and result["queue_resumed"] is False
        and result["model_connection_verified"] is False
    )
    assert fixture["model_calls"] == ["quiesced", "quiesced", "running"]
    assert (
        fixture["migrator"].call_count == 1
        and fixture["migrator"].call_args.args[1] == "migrator"
    )
    count = len(fixture["events"])
    assert run(fixture) == result
    assert len(fixture["events"]) == count and fixture["migrator"].call_count == 1
    assert fixture["snapshot"].call_count == fixture["stopped_gate"].call_count == 1


def test_control_schema_not_ready_does_not_rename_create_or_start(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        activation,
        "probe",
        Mock(side_effect=ValueError("ASC_INSTALL_RUNTIME_PROBE_SCHEMA_CHANGED")),
    )
    with pytest.raises(ValueError, match="SCHEMA_CHANGED"):
        run(fixture)
    assert not fixture["events"] and not fixture["migrator"].called
    assert not list(fixture["root"].glob("runtime-activation/*/selection.json"))


def test_lost_first_start_ack_resumes_same_release_and_migration(
    fixture: dict[str, Any],
) -> None:
    fixture["fail"]["after_start"] = True
    with pytest.raises(ValueError, match="DEADLINE"):
        run(fixture)
    result = run(fixture)
    assert result["runtime_started"] is True
    assert fixture["migrator"].call_count == 1 and fixture["snapshot"].call_count == 1
    assert len(fixture["events"]) == 27


def test_lost_selection_commit_preserves_original_probe_and_rechecks_fresh_readiness(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = activation.preserve
    failed = [False]

    def preserve(path: Path, value: dict[str, Any]) -> None:
        if path.name == "selection.json" and not failed[0]:
            failed[0] = True
            raise ValueError("ASC_INSTALL_TEST_INTERRUPTED")
        original(path, value)

    monkeypatch.setattr(activation, "preserve", preserve)
    with pytest.raises(ValueError, match="INTERRUPTED"):
        run(fixture)
    assert not fixture["events"]
    first = next(
        fixture["root"].glob("runtime-activation/*/initial-preflight.json")
    ).read_bytes()
    run(fixture)
    assert (
        next(
            fixture["root"].glob("runtime-activation/*/initial-preflight.json")
        ).read_bytes()
        == first
    )


def test_missing_migration_record_with_live_roles_never_migrates_again(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    path = next(fixture["root"].glob("runtime-activation/*/migration.json"))
    path.unlink()
    with pytest.raises(ValueError):
        run(fixture)
    assert fixture["migrator"].call_count == 1


@pytest.mark.parametrize("field", ["owner", "installation_id", "configuration_sha256"])
def test_wrong_cutover_proof_never_dispatches_roles(
    fixture: dict[str, Any], field: str
) -> None:
    fixture["snapshot"].return_value = {
        **fixture["snapshot"].return_value,
        field: "different",
    }
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        run(fixture)
    assert not fixture["events"]
