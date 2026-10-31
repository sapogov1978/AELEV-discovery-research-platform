"""The prepared client must be visible at the worker's actual mount root."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_installation_identity_operator import fixture as identity_fixture

from advance_screening.installation_identity_client import configure_client
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import artifacts
from advance_screening.installation_spire import configure, parameters
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen import ModelClient

REGISTERED_IDENTITY = identity_fixture
IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def fixture(request: pytest.FixtureRequest) -> dict[str, Any]:
    return request.getfixturevalue("identity_fixture")


def test_client_delivery_and_read_only_check_need_no_provider(
    fixture: dict[str, Any],
) -> None:
    plan = Plan.model_validate(fixture["document"]["plan"])
    first = configure_client(plan, fixture["docker"], IMAGE)
    volume = fixture["engine"].root / first["client_volume"]
    before = {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in volume.rglob("*")
        if p.is_file()
    }
    second = configure_client(plan, fixture["docker"], IMAGE)
    assert first == second
    assert (
        first["configuration_ready"] is True
        and first["peer_connection_verified"] is False
    )
    assert before == {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in volume.rglob("*")
        if p.is_file()
    }
    client = ModelClient(
        volume / "qwen",
        json.loads((volume / "qwen/connection.json").read_text())["model_digest"],
    )
    with pytest.raises(ModelUnavailable, match="SPIRE_IDENTITY_NOT_READY"):
        client.host_status("not-a-real-engine")
    assert not fixture["calls"]
    assert not any("docker.sock" in " ".join(c) for c in fixture["engine"].commands)


def test_generated_worker_and_trainer_mount_the_canonical_published_subdirectory(
    fixture: dict[str, Any],
) -> None:
    plan = Plan.model_validate(fixture["document"]["plan"])
    configure_client(plan, fixture["docker"], IMAGE)
    files, _ = artifacts(plan)
    recipe = json.loads(files["control.compose.json"])
    api_mounts = {
        item["target"]: item
        for item in recipe["services"]["advance-screening-api"]["volumes"]
    }
    for path, role in (
        ("/run/sql-renewal", "sql-renewal-status"),
        ("/run/telemetry-renewal", "telemetry-renewal-status"),
    ):
        reference = "advance-screening-" + role
        assert api_mounts[path] == {
            "type": "volume",
            "source": reference,
            "target": path,
            "read_only": True,
        }
        assert recipe["volumes"][reference] == {
            "name": plan.control.project + "_" + role,
            "external": True,
        }
    recipe = json.loads(files["control.compose.json"])
    volume = fixture["engine"].root / (plan.control.project + "_qwen-client")
    for role in ("worker", "trainer"):
        mounts = {
            m["target"]: m
            for m in recipe["services"]["advance-screening-" + role]["volumes"]
        }
        parent = mounts["/run/qwen"]
        assert parent["volume"] == {"subpath": "qwen"}
        assert parent["read_only"] is True
        published = volume / parent["volume"]["subpath"]
        assert (published / "connection.json").is_file()
        assert (published / "svid").is_dir() and not any((published / "svid").iterdir())
        assert mounts["/run/qwen/svid"]["read_only"] is True


@pytest.mark.parametrize(
    "damage", ["descriptor", "svid-file", "svid-link", "parent-mode"]
)
def test_unknown_client_data_is_not_repaired_or_overwritten(
    fixture: dict[str, Any], damage: str, tmp_path: Path
) -> None:
    plan = Plan.model_validate(fixture["document"]["plan"])
    report = configure_client(plan, fixture["docker"], IMAGE)
    volume = fixture["engine"].root / report["client_volume"]
    if damage == "descriptor":
        (volume / "qwen/connection.json").write_text('{"owner":"unknown"}')
    elif damage == "svid-file":
        (volume / "qwen/svid/unknown").write_text("must-stay")
    elif damage == "svid-link":
        (volume / "qwen/svid").rmdir()
        (volume / "qwen/svid").symlink_to(tmp_path, target_is_directory=True)
    else:
        os.chmod(volume / "qwen", 0o755)
    before = (volume / "qwen/connection.json").read_bytes()
    with pytest.raises(ValueError):
        configure_client(plan, fixture["docker"], IMAGE)
    assert (volume / "qwen/connection.json").read_bytes() == before
    if damage == "svid-file":
        assert (volume / "qwen/svid/unknown").read_text() == "must-stay"
    if damage == "svid-link":
        assert (volume / "qwen/svid").is_symlink()
    assert not fixture["calls"]


def test_read_only_configuration_check_creates_nothing(fixture: dict[str, Any]) -> None:
    plan = Plan.model_validate(fixture["document"]["plan"])
    root = fixture["root"] / "missing-client"
    with pytest.raises(ValueError):
        configure(parameters(plan), root, "control", verify_only=True)
    assert not root.exists()


def test_read_only_configuration_check_does_not_recreate_a_missing_placeholder(
    fixture: dict[str, Any],
) -> None:
    plan = Plan.model_validate(fixture["document"]["plan"])
    report = configure_client(plan, fixture["docker"], IMAGE)
    root = fixture["engine"].root / report["client_volume"]
    (root / "qwen/svid").rmdir()
    with pytest.raises(ValueError, match="NOT_READY"):
        configure(parameters(plan), root, "control", verify_only=True)
    assert not (root / "qwen/svid").exists()


def test_wrong_scope_stops_before_writing_any_material(fixture: dict[str, Any]) -> None:
    raw = fixture["document"]["plan"].copy()
    raw["installation_id"] = "bc7cafdc-2abb-4e48-b47c-411ed19f4ba3"
    plan = Plan.model_validate(raw)
    count = len(fixture["engine"].commands)
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        configure_client(plan, fixture["docker"], IMAGE)
    assert len(fixture["engine"].commands) == count
