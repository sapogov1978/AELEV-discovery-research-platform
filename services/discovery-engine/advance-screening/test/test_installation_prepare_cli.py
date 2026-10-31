"""The operator entry never confuses prepared configuration with deployment."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture, state_fixture
from test_installation_docker import IMAGE
from test_installation_plan import public_plan
from test_installation_preparation import MaterialEngine

from advance_screening import installation_prepare_cli as cli
from advance_screening.installation_bindings import derive
from advance_screening.installation_docker import Docker
from advance_screening.installation_operator import reserve


class ImageEngine(MaterialEngine):
    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        if list(arguments[:2]) == ["image", "inspect"]:
            self.commands.append(list(arguments))
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {"Labels": {"io.aelev.asc.installation-helper": "1"}},
                }
            ).encode()
        return super().__call__(arguments, payload)


def test_real_entry_reports_only_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = ImageEngine(tmp_path)
    document = public_plan()
    owner = Docker(
        document["control"]["project"],
        document["installation_id"],
        "test-engine",
        executor=engine,
    )
    name = owner.volume("operator")

    def factory(project: str, installation: str, daemon: str) -> Docker:
        return Docker(project, installation, daemon, executor=engine)

    monkeypatch.setattr(cli, "Docker", factory)
    result = cli.prepare(document, "test-engine", tmp_path / name)
    assert result["configuration"] == "COMPLETE"
    assert result["installation_ready"] is False
    assert result["runtime_started"] is False and result["queue_resumed"] is False
    assert result == cli.prepare(document, "test-engine", tmp_path / name)
    assert not any("compose" in args for args in engine.commands)


def test_foreign_operator_volume_is_rejected_before_root_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = ImageEngine(tmp_path)
    document = public_plan()
    engine.volumes[document["control"]["project"] + "_operator"] = {"Labels": {}}

    def factory(project: str, installation: str, daemon: str) -> Docker:
        return Docker(project, installation, daemon, executor=engine)

    monkeypatch.setattr(cli, "Docker", factory)
    destination = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="FOREIGN"):
        cli.prepare(document, "test-engine", destination)
    assert not destination.exists()
    assert all(args[0] not in {"run", "image", "pull"} for args in engine.commands)


def test_bad_plan_errors_do_not_echo_input_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    document = public_plan()
    document["password"] = "sensitive-input-must-not-be-logged"
    monkeypatch.setattr(
        cli.sys, "argv", ["prepare", "--plan", "-", "--daemon-id", "test-engine"]
    )
    monkeypatch.setattr(
        cli.sys,
        "stdin",
        SimpleNamespace(buffer=io.BytesIO(json.dumps(document).encode())),
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert "ASC_INSTALL_PLAN_INVALID" in caplog.text
    assert "sensitive-input-must-not-be-logged" not in caplog.text


@pytest.mark.parametrize("marker", ["existing-handover", "state-backups"])
def test_partial_handover_cannot_be_prepared_as_a_new_installation(
    tmp_path: Path, marker: str
) -> None:
    plan, _, _, _ = fixture()
    engine = ImageEngine(tmp_path)
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    root = tmp_path / owner.volume("operator")
    (root / marker).mkdir()
    before = list(engine.commands)
    with pytest.raises(ValueError, match="EXISTING_INVENTORY_REQUIRED"):
        cli.prepare(plan.public(), "test-engine", root, docker=owner)
    assert all(
        command[0] in {"info", "volume"} for command in engine.commands[len(before) :]
    )
    assert not (root / "installation-history.jsonl").exists()


def test_existing_entry_uses_a_separate_bound_repeatable_subjournal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, inventory, ui, raw = fixture()
    from test_installation_networks import network_fixture

    projection = derive(
        inventory, ui, raw, {}, state_fixture(inventory), network_fixture()
    )
    engine = ImageEngine(tmp_path)
    engine.networks.update(network_fixture()["networks"])
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    root = tmp_path / owner.volume("operator")

    def factory(project: str, installation: str, daemon: str) -> Docker:
        return Docker(project, installation, daemon, executor=engine)

    capture = Mock(return_value=projection)
    monkeypatch.setattr(cli, "Docker", factory)
    monkeypatch.setattr(cli, "capture", capture)
    result = cli.prepare(plan.public(), "test-engine", root, inventory=inventory)
    assert result["installation_ready"] is False and result["runtime_started"] is False
    journals = list(
        (root / "existing-configuration").glob("*/installation-history.jsonl")
    )
    assert len(journals) == 1
    assert not (root / "installation-history.jsonl").exists()
    before = journals[0].read_bytes()
    with pytest.raises(ValueError, match="EXISTING_INVENTORY_REQUIRED"):
        cli.prepare(plan.public(), "test-engine", root)
    assert journals[0].read_bytes() == before
    assert result == cli.prepare(
        plan.public(), "test-engine", root, inventory=inventory
    )
    assert journals[0].read_bytes() == before
    assert capture.call_count >= 6
    capture.side_effect = [projection, ValueError("ASC_INSTALL_DOCKER_UNAVAILABLE")]
    with pytest.raises(ValueError, match="DOCKER_UNAVAILABLE"):
        cli.prepare(plan.public(), "test-engine", root, inventory=inventory)
    assert journals[0].read_bytes() == before
    capture.side_effect = [
        projection,
        ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED"),
    ]
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        cli.prepare(plan.public(), "test-engine", root, inventory=inventory)
    assert json.loads(journals[0].read_bytes().splitlines()[-1])["result"] == "DRIFT"


def test_stale_existing_inventory_is_rejected_before_operator_root_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, inventory, _, _ = fixture()
    engine = ImageEngine(tmp_path)
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    owner.volume("operator")

    def factory(project: str, installation: str, daemon: str) -> Docker:
        return Docker(project, installation, daemon, executor=engine)

    monkeypatch.setattr(cli, "Docker", factory)
    monkeypatch.setattr(
        cli,
        "capture",
        Mock(side_effect=ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")),
    )
    destination = tmp_path / "not-created"
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        cli.prepare(plan.public(), "test-engine", destination, inventory=inventory)
    assert not destination.exists()
    assert not any(command[0] == "run" for command in engine.commands)


def test_existing_journal_namespace_never_follows_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, inventory, ui, raw = fixture()
    engine = ImageEngine(tmp_path)
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    root = tmp_path / owner.volume("operator")
    target = tmp_path / "unrelated"
    target.mkdir()
    # Reserve the normal owner before injecting the child symlink, as in an
    # existing persistent operator root; the child must not be adopted.
    reserve(owner, "test-engine", root)
    (root / "existing-configuration").symlink_to(target, target_is_directory=True)

    def factory(project: str, installation: str, daemon: str) -> Docker:
        return Docker(project, installation, daemon, executor=engine)

    monkeypatch.setattr(cli, "Docker", factory)
    monkeypatch.setattr(
        cli,
        "capture",
        Mock(return_value=derive(inventory, ui, raw, {}, state_fixture(inventory))),
    )
    with pytest.raises(ValueError, match="OPERATOR_ROOT_INVALID"):
        cli.prepare(plan.public(), "test-engine", root, inventory=inventory)
    assert not any(target.iterdir())
