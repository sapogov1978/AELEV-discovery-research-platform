"""Legacy journal names and recovery authority survive compiler preparation."""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture, state_fixture
from test_installation_networks import network_fixture

from advance_screening import installation_state as state
from advance_screening.installation_bindings import derive
from advance_screening.installation_docker import Docker
from advance_screening.installation_preparation import artifacts


def source() -> tuple[Mock, dict[str, Any], dict[str, Any]]:
    plan, inventory, _, _ = fixture()
    values = state_fixture(inventory)
    docker = Mock(
        spec=Docker, installation_id=plan.installation_id, project=plan.control.project
    )
    records = {
        value["name"]: {
            "Name": value["name"],
            "Driver": value["driver"],
            "Scope": value["scope"],
            "CreatedAt": value["created_at"],
            "Labels": value["labels"],
            "Options": None,
        }
        for value in values.values()
    }

    def inspect(kind: str, name: str) -> dict[str, Any]:
        assert kind == "volume"
        return copy.deepcopy(records[name])

    def consumers(name: str) -> list[str]:
        return [
            next(
                value["source_container_id"]
                for value in values.values()
                if value["name"] == name
            )
        ]

    docker.inspect.side_effect = inspect
    docker.volume_consumers.side_effect = consumers
    return docker, inventory, records


def test_capture_reads_only_metadata_of_two_exact_solely_owned_volumes() -> None:
    docker, inventory, records = source()
    before = copy.deepcopy(records)
    assert state.capture(docker, inventory) == state_fixture(inventory)
    assert records == before
    assert set(call[0] for call in docker.method_calls) == {
        "inspect",
        "volume_consumers",
    }
    assert docker.inspect.call_count == 4 and docker.volume_consumers.call_count == 2


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "driver",
        "scope",
        "options",
        "role",
        "owner",
        "installation",
        "project",
        "timestamp",
        "unknown_label",
        "shared",
        "unmounted",
        "readonly",
        "bind",
    ],
)
def test_unsupported_or_shared_state_is_not_adopted(defect: str) -> None:
    docker, inventory, records = source()
    target = next(iter(records.values()))
    if defect == "missing":
        docker.inspect.side_effect = None
        docker.inspect.return_value = None
    elif defect in {"driver", "scope"}:
        target[defect.title()] = "foreign"
    elif defect == "options":
        target["Options"] = {"type": "nfs"}
    elif defect == "role":
        target["Labels"]["com.docker.compose.volume"] = "other-data"
    elif defect in {"owner", "installation", "project"}:
        target["Labels"]["io.aelev." + defect] = "foreign"
    elif defect == "timestamp":
        target["CreatedAt"] = "not-a-time"
    elif defect == "unknown_label":
        target["Labels"]["private-label"] = "not-exported"
    elif defect == "shared":
        docker.volume_consumers.side_effect = None
        docker.volume_consumers.return_value = ["a" * 64, "b" * 64]
    else:
        row = next(
            row for row in inventory["containers"] if row["role"] == "status-publisher"
        )
        if defect == "unmounted":
            row["mounts"] = []
        elif defect == "readonly":
            row["mounts"][0]["read_only"] = True
        else:
            row["mounts"][0]["type"] = "bind"
    with pytest.raises(ValueError, match="ASC_INSTALL_STATE_"):
        state.capture(docker, inventory)
    assert not docker.volume.called and not docker.task.called


def test_volume_recreated_during_read_is_not_the_same_state() -> None:
    docker, inventory, records = source()
    first = next(iter(records.values()))
    changed = {**first, "CreatedAt": "2026-10-21T00:00:00Z"}
    docker.inspect.side_effect = [first, changed]
    with pytest.raises(ValueError, match="STATE_VOLUME_CHANGED"):
        state.capture(docker, inventory)


def test_explicitly_owned_new_profile_is_valid_without_legacy_compose_labels() -> None:
    docker, inventory, records = source()
    for role in state.ROLES:
        record = records["previous_" + role]
        record["Labels"] = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": inventory["installation_id"],
            "io.aelev.project": inventory["source_project"],
            "io.aelev.role": role,
        }
    assert len(state.capture(docker, inventory)) == 2
    records["previous_status-data"]["Labels"]["io.aelev.project"] = "foreign"
    with pytest.raises(ValueError, match="OWNER_MISMATCH"):
        state.capture(docker, inventory)


def test_compilation_reuses_physical_journals_and_defers_native_recovery() -> None:
    plan, inventory, ui, raw = fixture()
    metadata = state_fixture(inventory)
    selected = derive(inventory, ui, raw, {}, metadata, network_fixture())
    before = copy.deepcopy(metadata)
    files, bundles = artifacts(plan, existing=selected)
    model = json.loads(files["control.compose.json"])
    for role, (source_role, target) in state.ROLES.items():
        assert model["volumes"]["advance-screening-" + role] == {
            "name": metadata[role]["name"],
            "external": True,
        }
        mounts = model["services"]["advance-screening-" + source_role]["volumes"]
        assert (
            next(mount for mount in mounts if mount["target"] == target)["source"]
            == "advance-screening-" + role
        )
    for row in inventory["containers"]:
        service = model["services"]["advance-screening-" + row["role"]]
        assert service["container_name"] == row["name"]
        assert service["restart"] == "no"
    assert "advance-screening-telemetry-data-init" not in model["services"]
    assert all(role not in bundles for role in state.ROLES)
    assert metadata == before


def test_compiler_cannot_silently_create_fresh_journals_without_proof() -> None:
    plan, inventory, ui, raw = fixture()
    with pytest.raises(ValueError, match="STATE_NOT_VERIFIED"):
        artifacts(plan, existing=derive(inventory, ui, raw, {}))


@pytest.mark.parametrize(
    "defect", ["policy", "attempts", "counter", "same_name", "source"]
)
def test_invalid_recovery_or_source_reference_is_rejected(defect: str) -> None:
    plan, inventory, ui, raw = fixture()
    values = state_fixture(inventory)
    if defect == "policy":
        inventory["containers"][0]["restart_policy"]["Name"] = "unknown"
    elif defect == "attempts":
        inventory["containers"][0]["restart_policy"]["MaximumRetryCount"] = True
    elif defect == "counter":
        inventory["containers"][0]["restart_count"] = -1
    elif defect == "same_name":
        inventory["containers"][0]["name"] = inventory["containers"][1]["name"]
    else:
        values["status-data"]["source_container_id"] = "f" * 64
    with pytest.raises(ValueError, match="STATE_"):
        artifacts(plan, existing=derive(inventory, ui, raw, {}, values))


@pytest.mark.parametrize(
    "raw",
    [
        b"invalid\n",
        b"a" * 64 + b"\n" + b"a" * 64,
        b"\n".join([f"{i:064x}".encode() for i in range(33)]),
    ],
)
def test_docker_consumer_list_cannot_adopt_malformed_or_ambiguous_ids(
    raw: bytes,
) -> None:
    calls: list[list[str]] = []

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        assert payload is None
        command = list(arguments)
        calls.append(command)
        if command[0] == "info":
            return b'{"ID":"test-engine","OSType":"linux"}'
        assert command == [
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            "volume=previous_status-data",
            "--format",
            "{{.ID}}",
        ]
        return raw

    plan, _, _, _ = fixture()
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=execute
    )
    with pytest.raises(ValueError, match="CONSUMERS_INVALID"):
        owner.volume_consumers("previous_status-data")
    before = len(calls)
    with pytest.raises(ValueError, match="SOURCE_INVALID"):
        owner.volume_consumers("--unsafe")
    assert len(calls) == before
