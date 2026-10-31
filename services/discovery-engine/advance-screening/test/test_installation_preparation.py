"""Reconcile the real recipe using isolated volumes and an in-process engine."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_installation_docker import IMAGE, Engine
from test_installation_plan import public_plan

from advance_screening import installation_egress_staging as egress_staging
from advance_screening import installation_material as material
from advance_screening import installation_preparation as preparation
from advance_screening.installation_docker import Docker
from advance_screening.installation_journal import Journal
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import Preparation, artifacts, resolve


def test_preparation_compiles_source_not_a_previous_deployed_derivative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_DEPLOYMENT_COMPOSE_FILE", "/foreign/old.compose.json")
    command = Mock(
        return_value=SimpleNamespace(returncode=0, stdout=b'{"services":{}}')
    )
    monkeypatch.setattr(preparation.subprocess, "run", command)
    preparation.resolve(Plan.model_validate(public_plan()))
    args = command.call_args.args[0]
    assert args[args.index("-f") + 1].endswith("/compose.source.yml")
    assert "AELEV_ASC_DEPLOYMENT_COMPOSE_FILE" not in command.call_args.kwargs["env"]


class MaterialEngine(Engine):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root
        self.lost_ack = False
        self.consumers: dict[str, list[str]] = {}

    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[0] == "ps":
            self.commands.append(args)
            selected = next(item for item in args if item.startswith("volume="))
            return "\n".join(
                self.consumers.get(selected.removeprefix("volume="), [])
            ).encode()
        if args[0] != "run":
            raw = super().__call__(arguments, payload)
            if args[:2] == ["volume", "create"]:
                self.volumes[args[-1]].update(
                    {"Driver": "local", "Scope": "local", "Options": None}
                )
                (self.root / args[-1]).mkdir(mode=0o700)
            return raw
        self.commands.append(args)
        module = args[args.index("-m") + 1]
        assert module in {
            "advance_screening.installation_material",
            "advance_screening.installation_egress_staging",
        }
        action = args[args.index("-m") + 2]
        mounts = [
            args[index + 1] for index, item in enumerate(args) if item == "--mount"
        ]
        assert len(mounts) == 1
        name = dict(part.split("=", 1) for part in mounts[0].split(",") if "=" in part)[
            "source"
        ]
        role = self.volumes[name]["Labels"]["io.aelev.role"]
        root = self.root / name
        if module == "advance_screening.installation_egress_staging":
            assert payload is not None
            return json.dumps(
                egress_staging.refresh(
                    root, json.loads(payload), args[args.index("--installation-id") + 1]
                )
            ).encode()
        if action == "initialize":
            return b""
        if action == "snapshot-observation":
            assert payload is None and mounts[0].endswith(",readonly")
            return json.dumps(
                material.snapshot_observation(
                    root, args[args.index("--installation-id") + 1]
                )
            ).encode()
        assert payload is not None
        document = json.loads(payload)
        assert document["role"] == role
        if action == "verify":
            try:
                material.seed(root, document, verify_only=True)
            except (ValueError, OSError):
                return b'{"ready":false}'
            return b'{"ready":true}'
        assert action == "seed"
        material.seed(root, document, replace="--replace" in args)
        if self.lost_ack:
            self.lost_ack = False
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return b""


def setup(tmp_path: Path) -> tuple[Preparation, MaterialEngine]:
    plan = Plan.model_validate(public_plan())
    engine = MaterialEngine(tmp_path)
    docker = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    journal = Journal(
        tmp_path / "operator",
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id="test-engine",
        public_plan=plan.public(),
    )
    return Preparation(plan, docker, journal, IMAGE), engine


def test_generated_artifacts_are_deterministic_and_contain_no_host_binds() -> None:
    plan = Plan.model_validate(public_plan())
    first = artifacts(plan)
    assert first == artifacts(plan)
    files, bundles = first
    recipe = json.loads(files["control.compose.json"])
    assert all(
        item["type"] == "volume"
        for service in recipe["services"].values()
        for item in service["volumes"]
    )
    assert set(bundles) == {"ui-nginx", "ui-public", "observation-configuration"}
    assert "UNCONFIGURED" in files["control.compose.json"].decode()


def test_environment_cannot_override_the_owner_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_UI_IDENTITY_URL", "https://wrong.example.invalid")
    monkeypatch.setenv("COMPOSE_FILE", "/missing/foreign.yml")
    monkeypatch.setenv("DOCKER_CONTEXT", "remote-context")
    compiled = resolve(Plan.model_validate(public_plan()))
    assert "wrong.example.invalid" not in json.dumps(compiled)


def test_preparation_repeat_verifies_without_redelivering(tmp_path: Path) -> None:
    preparation, engine = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    count = len(engine.commands)
    with preparation.journal.exclusive():
        preparation.run()
    repeated = engine.commands[count:]
    assert preparation.verified()
    assert all(
        args[:2] not in (["volume", "create"], ["network", "create"])
        for args in repeated
    )
    assert all("seed" not in args and "initialize" not in args for args in repeated)
    assert preparation.journal.records[-1]["result"] == "COMPLETE"
    assert not any(
        "compose" in args or args[0] in {"start", "restart", "exec"}
        for args in engine.commands
    )


def test_lost_delivery_ack_resumes_the_same_bundle(tmp_path: Path) -> None:
    preparation, engine = setup(tmp_path)
    engine.lost_ack = True
    with (
        preparation.journal.exclusive(),
        pytest.raises(ValueError, match="DOCKER_OPERATION_FAILED"),
    ):
        preparation.run()
    assert preparation.journal.records[-1]["result"] == "UNCONFIRMED"
    with preparation.journal.exclusive():
        preparation.run()
    assert preparation.verified()
    assert preparation.journal.records[-1]["result"] == "COMPLETE"


def test_completed_configuration_is_not_restored_after_drift(tmp_path: Path) -> None:
    preparation, engine = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    ui = (
        tmp_path
        / (preparation.plan.control.project + "_ui-public")
        / "runtime-config.json"
    )
    ui.write_bytes(b"unexpected-external-change")
    count = len(engine.commands)
    with (
        preparation.journal.exclusive(),
        pytest.raises(ValueError, match="RESOURCE_CHANGED"),
    ):
        preparation.run()
    assert preparation.journal.records[-1]["result"] == "DRIFT"
    assert ui.read_bytes() == b"unexpected-external-change"
    assert all("seed" not in args for args in engine.commands[count:])


def test_foreign_material_volume_is_not_adopted(tmp_path: Path) -> None:
    preparation, engine = setup(tmp_path)
    engine.volumes[preparation.plan.control.project + "_ui-nginx"] = {"Labels": {}}
    with preparation.journal.exclusive(), pytest.raises(ValueError, match="FOREIGN"):
        preparation.run()
    assert not any("seed" in args for args in engine.commands)


def test_modified_shipped_configuration_does_not_replace_completed_files(
    tmp_path: Path,
) -> None:
    preparation, engine = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    preparation.files["control.compose.json"] += b"\n"
    count = len(engine.commands)
    with (
        preparation.journal.exclusive(),
        pytest.raises(ValueError, match="RESOURCE_CHANGED"),
    ):
        preparation.run()
    assert preparation.journal.records[-1]["result"] == "DRIFT"
    assert all("seed" not in args for args in engine.commands[count:])
