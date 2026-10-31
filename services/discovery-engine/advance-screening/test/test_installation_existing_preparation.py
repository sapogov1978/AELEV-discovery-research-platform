"""Existing configuration uses the old identities and exact immutable model bytes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture, state_fixture
from test_installation_docker import IMAGE
from test_installation_networks import network_fixture
from test_installation_preparation import MaterialEngine

from advance_screening.installation_bindings import ExistingBindings, derive
from advance_screening.installation_configuration import environment
from advance_screening.installation_docker import Docker
from advance_screening.installation_journal import Journal
from advance_screening.installation_preparation import (
    Preparation,
    artifacts,
    preparation_plan,
    resolve,
)
from advance_screening.json_codec import encode


def selected() -> ExistingBindings:
    _, inventory, ui, raw = fixture()
    return derive(inventory, ui, raw, {}, state_fixture(inventory), network_fixture())


def setup(tmp_path: Path) -> tuple[Preparation, MaterialEngine, Mock]:
    plan, _, _, _ = fixture()
    projection = selected()
    engine = MaterialEngine(tmp_path)
    engine.networks.update(network_fixture()["networks"])
    docker = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    journal = Journal(
        tmp_path / "operator",
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id="test-engine",
        public_plan=preparation_plan(plan, IMAGE, projection),
    )
    source = Mock(return_value=True)
    return (
        Preparation(
            plan, docker, journal, IMAGE, existing=projection, source_check=source
        ),
        engine,
        source,
    )


def test_compiler_preserves_old_clients_and_release_without_mutating_recipe() -> None:
    plan, _, ui, raw = fixture()
    projection = selected()
    recipe = resolve(plan)
    before = encode(recipe)
    files, bundles = artifacts(plan, resolver=lambda _: recipe, existing=projection)
    assert encode(recipe) == before
    assert files["existing-bindings.json"] == projection.document
    assert bundles["model-release"] == {"qwen-review.json": raw}
    assert json.loads(bundles["ui-public"]["runtime-config.json"]) == ui
    compiled = json.loads(files["control.compose.json"])
    for service in compiled["services"].values():
        values = service.get("environment", {})
        if "AELEV_ASC_OIDC_CLIENT_ID" in values:
            assert values["AELEV_ASC_OIDC_CLIENT_ID"] == "old-swagger"
        if "AELEV_ASC_PRESENTATION_UI_CLIENT_ID" in values:
            assert values["AELEV_ASC_PRESENTATION_UI_CLIENT_ID"] == "old-status"
        if "AELEV_ASC_MODEL_DIGEST" in values:
            assert (
                values["AELEV_ASC_MODEL_DIGEST"]
                == environment(plan, existing=projection)["AELEV_ASC_MODEL_DIGEST"]
            )
            assert values["AELEV_ASC_MODEL_FILE"] == "/run/model/qwen-review.json"
    assert "UNCONFIGURED" not in files["control.compose.json"].decode()
    manifest = json.loads(files["configuration-manifest.json"])
    assert (
        manifest["existing-bindings.json"]
        == hashlib.sha256(projection.document).hexdigest()
    )
    assert manifest["model-release/qwen-review.json"] == hashlib.sha256(raw).hexdigest()


def test_explicit_release_override_cannot_replace_the_old_model() -> None:
    plan, _, _, _ = fixture()
    with pytest.raises(ValueError, match="EXISTING_MODEL_CHANGED"):
        environment(plan, existing=selected(), release_digest="sha256:" + "f" * 64)
    assert environment(plan)["AELEV_ASC_MODEL_DIGEST"] == "UNCONFIGURED"
    assert "model-release" not in artifacts(plan)[1]


def test_browser_origin_and_publisher_endpoint_are_preserved_independently() -> None:
    plan, inventory, ui, raw = fixture()
    ui["platform_ui_origin"] = "https://127.0.0.1:18082"
    projection = derive(
        inventory, ui, raw, {}, state_fixture(inventory), network_fixture()
    )
    values = environment(plan, existing=projection)
    assert values["AELEV_ASC_PLATFORM_UI_ORIGIN"] == ui["platform_ui_origin"]
    assert values["AELEV_ASC_PRESENTATION_UI_URL"] == plan.observability.platform_url
    assert values["AELEV_ASC_PRESENTATION_UI_IDENTITY_URL"] == (
        plan.identity.operator_url
    )
    _, bundles = artifacts(plan, existing=projection)
    assert json.loads(bundles["ui-public"]["runtime-config.json"]) == ui
    assert ui["platform_ui_origin"] in bundles["ui-nginx"]["default.conf"].decode()


def test_source_origin_cannot_inject_compose_interpolation() -> None:
    plan, inventory, ui, raw = fixture()
    ui["platform_ui_origin"] = "https://$unexpected.example.invalid"
    projection = derive(
        inventory, ui, raw, {}, state_fixture(inventory), network_fixture()
    )
    with pytest.raises(ValueError, match="COMPOSE_VALUE_INVALID"):
        environment(plan, existing=projection)


def test_existing_lora_confirmation_is_preserved_but_never_invented() -> None:
    plan, inventory, ui, raw = fixture()
    assert (
        environment(plan, existing=selected())["AELEV_ASC_LORA_VALIDATION_CONFIRMED"]
        == "false"
    )
    for row in inventory["containers"]:
        if row["role"] in {"worker", "trainer"}:
            row["environment"]["AELEV_ASC_LORA_VALIDATION_CONFIRMED"] = "true"
    projection = derive(
        inventory, ui, raw, {}, state_fixture(inventory), network_fixture()
    )
    files, _ = artifacts(plan, existing=projection)
    services = json.loads(files["control.compose.json"])["services"]
    assert (
        services["advance-screening-trainer"]["environment"][
            "AELEV_ASC_LORA_VALIDATION_CONFIRMED"
        ]
        == "true"
    )
    worker = next(row for row in inventory["containers"] if row["role"] == "worker")
    del worker["environment"]["AELEV_ASC_LORA_VALIDATION_CONFIRMED"]
    assert derive(inventory, ui, raw, {}).public()["lora_validation_confirmed"] is True
    inventory["containers"][0]["environment"][
        "AELEV_ASC_LORA_VALIDATION_CONFIRMED"
    ] = "false"
    worker["environment"]["AELEV_ASC_LORA_VALIDATION_CONFIRMED"] = "false"
    with pytest.raises(ValueError, match="BINDINGS_INCONSISTENT"):
        derive(inventory, ui, raw, {})


def test_existing_preparation_needs_a_bound_journal_and_live_source_check(
    tmp_path: Path,
) -> None:
    preparation, _, _ = setup(tmp_path)
    for callback in (None, Mock(return_value=True)):
        preparation.journal.binding["plan_digest"] = "wrong"
        with pytest.raises(ValueError, match="SOURCE_NOT_BOUND"):
            Preparation(
                preparation.plan,
                preparation.docker,
                preparation.journal,
                IMAGE,
                existing=selected(),
                source_check=callback,
            )


def test_existing_configuration_is_repeatable_without_new_seed_or_model_process(
    tmp_path: Path,
) -> None:
    preparation, engine, source = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    model = (
        tmp_path
        / (preparation.plan.control.project + "_model-release")
        / "qwen-review.json"
    )
    assert model.read_bytes() == selected().release
    history = preparation.journal.path.read_bytes()
    count = len(engine.commands)
    with preparation.journal.exclusive():
        preparation.run()
    assert preparation.journal.path.read_bytes() == history
    assert not any(
        "seed" in command or command[0] in {"start", "restart", "exec"}
        for command in engine.commands[count:]
    )
    assert source.call_count >= 4


def test_changed_source_before_delivery_never_writes_configuration(
    tmp_path: Path,
) -> None:
    preparation, engine, source = setup(tmp_path)
    source.side_effect = [True, False]
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="SOURCE_CHANGED"
    ):
        preparation.run()
    assert not preparation.destination.exists()
    assert not any(command[0] == "run" for command in engine.commands)
    assert preparation.journal.records[-1]["result"] == "UNCONFIRMED"


def test_source_drift_after_completion_is_sticky_without_repair(tmp_path: Path) -> None:
    preparation, engine, source = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    count = len(engine.commands)
    source.return_value = False
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="RESOURCE_CHANGED"
    ):
        preparation.run()
    assert preparation.journal.records[-1]["result"] == "DRIFT"
    source.return_value = True
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="RESOURCE_CHANGED"
    ):
        preparation.run()
    assert not any(command[0] == "run" for command in engine.commands[count:])


def test_source_change_during_material_verification_cannot_complete(
    tmp_path: Path,
) -> None:
    preparation, _, source = setup(tmp_path)
    source.side_effect = [True, True, True, False]
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="PHASE_NOT_READY"
    ):
        preparation.run()
    assert preparation.journal.records[-1]["result"] == "UNCONFIRMED"
    assert not any(
        event["result"] == "COMPLETE" for event in preparation.journal.records
    )


def test_observation_failure_does_not_turn_completion_into_drift(
    tmp_path: Path,
) -> None:
    preparation, _, source = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    history = preparation.journal.path.read_bytes()
    source.side_effect = ValueError("ASC_INSTALL_DOCKER_UNAVAILABLE")
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="DOCKER_UNAVAILABLE"
    ):
        preparation.run()
    assert preparation.journal.path.read_bytes() == history
    source.side_effect = None
    with preparation.journal.exclusive():
        preparation.run()


def test_managed_model_drift_is_not_overwritten(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    model = (
        tmp_path
        / (preparation.plan.control.project + "_model-release")
        / "qwen-review.json"
    )
    model.write_bytes(b"different model release")
    count = len(engine.commands)
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="RESOURCE_CHANGED"
    ):
        preparation.run()
    assert model.read_bytes() == b"different model release"
    assert not any("seed" in command for command in engine.commands[count:])
