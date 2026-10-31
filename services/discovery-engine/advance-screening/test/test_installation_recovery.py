"""The installer requests only its exact nine existing recovery targets."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from test_installation_inventory import fixture

from advance_screening.installation_inventory import collect
from advance_screening.installation_recovery import capture, command


def request() -> tuple[Any, dict[str, Any], dict[str, Any]]:
    docker, supplied, records, _ = fixture()
    for row in records.values():
        row["Config"]["Labels"]["com.docker.compose.config-hash"] = "b" * 64
    inventory = collect(docker, supplied)
    return docker, inventory, records


def test_capture_nine_fixed_predecessors_contains_no_secret() -> None:
    docker, inventory, _ = request()
    value = capture(docker, inventory)
    assert len(value["targets"]) == 9
    assert {r["name"] for r in value["targets"]} == {
        r["name"].removeprefix("/") for r in inventory["containers"]
    }
    assert "SECRET" not in str(value)
    assert "password" not in str(value).lower()
    assert command(value, "suspend")["action"] == "suspend"
    assert value["action"] == "status"


def test_replacement_requires_all_nine_old_native_counts() -> None:
    docker, inventory, _ = request()
    value = capture(docker, inventory)
    replacements = {r["name"]: (3, "sha256:" + "c" * 64) for r in value["targets"]}
    result = command(value, "replace", replacements=replacements)
    assert all(r["previous_native_count"] == 3 for r in result["targets"])
    replacements.pop(next(iter(replacements)))
    with pytest.raises(ValueError, match="REPLACEMENTS_INVALID"):
        command(value, "replace", replacements=replacements)


def test_missing_role_and_changed_predecessor_close_capture() -> None:
    docker, inventory, records = request()
    missing = copy.deepcopy(inventory)
    missing["containers"].pop()
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        capture(docker, missing)
    records[next(iter(records))]["RestartCount"] += 1
    with pytest.raises(ValueError, match="PREDECESSOR_CHANGED"):
        capture(docker, inventory)
