"""The cutover chain requires real stopped receipts, then one exact generation."""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture as plan_fixture
from test_installation_handover import fixture as handover_fixture  # noqa: F401
from test_installation_handover import run as quiesce

from advance_screening import installation_cutover_snapshot as snapshot
from advance_screening.installation_plan import Plan

_REGISTERED_HANDOVER_FIXTURE = handover_fixture


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("handover_fixture")
    plan, _, _, _ = plan_fixture()
    public = plan.public()
    public["control"]["project"] = data["docker"].project
    public["postgresql"].update(database="advance_screening", role="advance_screening")
    plan = Plan.model_validate(public)
    assert plan.installation_id == data["document"]["inventory"]["installation_id"]
    docker = data["docker"]
    original = docker.inspect.side_effect
    modern = {
        "io.aelev.asc.installation-helper": "1",
        "io.aelev.asc.restore-helper": "1",
        "io.aelev.asc.database-generation": "1",
    }

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        value = original(kind, name)
        if value is not None and kind == "image":
            value["Config"]["Labels"].update(modern)
        return value

    docker.inspect.side_effect = inspect
    docker.image.return_value = "sha256:" + "a" * 64
    calls: list[str] = []
    source = {
        "schema_head": "fixture-head",
        "tables": {"sites": {"rows": 5, "sha256": "b" * 64}},
        "process_control": [
            {"role": "worker", "desired_state": "PAUSED", "revision": 2}
        ],
    }
    latest: dict[str, Any] = {}

    def backup(*_args: Any, generation: str) -> dict[str, Any]:
        calls.append("backup")
        latest.clear()
        latest.update(
            {
                "generation_sha256": generation,
                "sha256": "c" * 64,
                "source_database": copy.deepcopy(source),
            }
        )
        return copy.deepcopy(latest)

    def restore(*_args: Any, generation: str) -> dict[str, Any]:
        calls.append("restore")
        assert latest["generation_sha256"] == generation
        return {"archive": copy.deepcopy(latest), "database": copy.deepcopy(source)}

    monkeypatch.setattr(snapshot, "backup", backup)
    monkeypatch.setattr(snapshot, "restore", restore)
    return {
        **data,
        "plan": plan,
        "calls": calls,
        "modern": modern,
        "source": source,
        "request": {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "handover": data["document"],
            "restore_image": "sha256:" + "a" * 64,
        },
    }


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return snapshot.run(
        fixture["request"], fixture["docker"], "test-engine", fixture["root"]
    )


def test_generation_chain_preserves_stops_and_reuses_exact_selection(
    fixture: dict[str, Any],
) -> None:
    quiesce(fixture)
    first = run(fixture)
    assert first["code"] == "ASC_INSTALL_CUTOVER_SNAPSHOT_VERIFIED_NOT_DEPLOYED"
    assert not first["runtime_switched"] and not first["queue_resumed"]
    assert run(fixture) == first and fixture["calls"] == ["backup", "restore"] * 2
    assert len(fixture["commands"]) == 9


def test_missing_handover_never_stops_or_backs_up(fixture: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="HANDOVER_NOT_COMPLETE"):
        run(fixture)
    assert fixture["commands"] == fixture["calls"] == []


@pytest.mark.parametrize(
    "defect", ["helper", "restarted", "selection", "database", "running"]
)
def test_wrong_generation_precondition_or_restoration_never_publishes_ready(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    defect: str,
) -> None:
    quiesce(fixture)
    if defect == "helper":
        fixture["modern"].pop("io.aelev.asc.database-generation")
    elif defect == "restarted":
        row = next(iter(fixture["records"].values()))
        row["State"].update(Running=True, StartedAt="2026-10-22T13:00:00Z")
    elif defect == "selection":
        run(fixture)
        fixture["docker"].image.return_value = "sha256:" + "f" * 64
    elif defect == "running":
        fixture["source"]["process_control"][0]["desired_state"] = "RUNNING"
    else:

        def wrong_restore(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"database": {"wrong": True}, "archive": {}}

        monkeypatch.setattr(snapshot, "restore", wrong_restore)
    with pytest.raises(ValueError):
        run(fixture)
    if defect != "selection":
        assert not list(fixture["root"].glob("cutover-snapshots/*/result.json"))
    assert len(fixture["commands"]) == 9


def prepare_request(fixture: dict[str, Any]) -> dict[str, Any]:
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": fixture["request"]["plan"],
        "inventory": fixture["document"]["inventory"],
        "restore_image": fixture["request"]["restore_image"],
    }
    fixture["request"]["preparation"] = value
    return value


def test_snapshot_binds_and_rechecks_the_same_prepared_configuration(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    quiesce(fixture)
    request = prepare_request(fixture)
    configuration = {
        "images": {"installer": "sha256:" + "a" * 64},
        "restore_image": "sha256:" + "a" * 64,
        "preparation_sha256": "d" * 64,
    }
    verify = Mock(return_value=configuration)
    monkeypatch.setattr(snapshot.prepared, "completed", verify)
    first = run(fixture)
    assert first["configuration_sha256"] == snapshot.digest(configuration)
    assert first["preparation_sha256"] == "d" * 64
    assert verify.call_count == 2
    assert all(call.args[0] == request for call in verify.call_args_list)
    assert fixture["calls"] == ["backup", "restore"]
    assert first["runtime_switched"] is False and first["queue_resumed"] is False


@pytest.mark.parametrize("defect", ["missing-proof", "scope", "images", "late-drift"])
def test_preparation_failure_never_publishes_a_bound_snapshot(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    quiesce(fixture)
    request = prepare_request(fixture)
    configuration = {
        "images": {"installer": "sha256:" + "a" * 64},
        "restore_image": "sha256:" + "a" * 64,
        "preparation_sha256": "d" * 64,
    }
    verify = Mock(return_value=configuration)
    if defect == "scope":
        request["inventory"] = copy.deepcopy(request["inventory"])
        request["inventory"]["containers"][0]["restart_count"] += 1
    elif defect == "missing-proof":
        verify.side_effect = ValueError("ASC_INSTALL_PREPARED_NOT_COMPLETE")
    elif defect == "images":
        configuration["restore_image"] = "sha256:" + "f" * 64
    else:
        verify.side_effect = [
            configuration,
            {**configuration, "preparation_sha256": "e" * 64},
        ]
    monkeypatch.setattr(snapshot.prepared, "completed", verify)
    with pytest.raises(ValueError, match="ASC_INSTALL_"):
        run(fixture)
    assert not list(fixture["root"].glob("cutover-snapshots/*/result.json"))
    assert fixture["calls"] == (["backup", "restore"] if defect == "late-drift" else [])
    if defect == "late-drift":
        assert list(fixture["root"].glob("cutover-snapshots/*/backup.json"))
        assert list(fixture["root"].glob("cutover-snapshots/*/restore.json"))
    if defect == "scope":
        assert not verify.called
