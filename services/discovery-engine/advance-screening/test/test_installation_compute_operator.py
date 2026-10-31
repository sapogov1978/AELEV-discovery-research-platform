"""Compute preparation stays inside its owner and delegates SPIRE admission."""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_compute_configuration import plan
from test_installation_identity_operator import provider_volume
from test_installation_preparation import MaterialEngine

from advance_screening import installation_compute_operator as operator
from advance_screening.installation_docker import Docker


class ComputeEngine(MaterialEngine):
    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[0] == "ps":
            self.commands.append(args)
            return b""
        if args[0] == "run" and any(
            module in args
            for module in (
                "advance_screening.installation_spire",
                "advance_screening.installation_native",
                "advance_screening.compute_bootstrap",
            )
        ):
            self.commands.append(args)
            return b""
        return super().__call__(arguments, payload)


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    selected = plan()
    engine = ComputeEngine(tmp_path)
    docker = Docker(
        selected.control.project,
        selected.installation_id,
        "test-engine",
        executor=engine,
    )
    docker.volume("operator")
    engine.volumes[selected.agent_project("compute") + "_svid"] = provider_volume(
        selected.agent_project("compute"), "svid"
    )
    engine.volumes[selected.agent_project("compute") + "_svid"]["Options"] = {
        "type": "tmpfs",
        "device": "tmpfs",
        "o": "size=2m,uid=10001,gid=10001,mode=0700",
    }
    images = {"installer": "sha256:" + "a" * 64, "compute": "sha256:" + "b" * 64}
    metadata = {
        images["installer"]: {
            "Labels": {
                "io.aelev.asc.compute-bootstrap": "1",
                "io.aelev.asc.recovery-handoff": "1",
            }
        },
        images["compute"]: {
            "Labels": {"io.aelev.asc.compute-bootstrap": "1"},
            "Entrypoint": ["python", "-m", "advance_screening.compute_bootstrap"],
            "Cmd": ["serve-native"],
        },
    }
    inspected = Docker.inspect

    def inspect(self: Docker, kind: str, name: str) -> dict[str, Any] | None:
        if kind == "image":
            return {"Id": name, "Config": metadata[name]}
        return inspected(self, kind, name)

    monkeypatch.setattr(Docker, "inspect", inspect)

    def select_image(reference: str, **_kwargs: Any) -> str:
        return next(
            v for k, v in images.items() if getattr(selected.images, k) == reference
        )

    monkeypatch.setattr(docker, "image", select_image)
    identity = Mock(return_value={"identity_ready": True})
    monkeypatch.setattr(operator.identities, "run", identity)
    started = Mock(return_value={"runtime_started": True, "model_ready": False})
    monkeypatch.setattr(operator.runtime, "start", started)
    # Real canonical Compose compilation is covered separately. This fixture
    # isolates orchestration and uses no daemon, credentials or model downloads.
    monkeypatch.setattr(
        operator.configuration, "resolve", Mock(return_value={"fixture": True})
    )
    monkeypatch.setattr(
        operator.configuration,
        "compile_model",
        Mock(return_value={"services": {}, "volumes": {}, "networks": {}}),
    )
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "compute-prepare",
        "plan": selected.public(),
        "release": {"engine_digest": "c" * 64, "backend_port": 18189},
    }
    return dict(
        document=document,
        plan=selected,
        engine=engine,
        docker=docker,
        identity=identity,
        started=started,
        metadata=metadata,
        root=tmp_path / "operator-root",
    )


def run(value: dict[str, Any]) -> dict[str, Any]:
    return operator.run(
        value["document"], value["docker"], "test-engine", value["root"]
    )


def test_explicit_compute_subnet_uses_existing_owned_network_guard(
    fixture: dict[str, Any],
) -> None:
    fixture["document"]["plan"]["compute"]["access_subnet"] = "10.253.39.0/24"
    first = run(fixture)
    assert run(fixture) == first
    creations = [
        c for c in fixture["engine"].commands if c[:2] == ["network", "create"]
    ]
    assert len(creations) == 1
    assert creations[0][creations[0].index("--subnet") + 1] == "10.253.39.0/24"
    starts = fixture["started"].call_count
    fixture["document"]["plan"]["compute"]["access_subnet"] = "10.253.40.0/24"
    with pytest.raises(ValueError, match="NETWORK_SCOPE_MISMATCH"):
        run(fixture)
    assert fixture["started"].call_count == starts
    assert (
        len([c for c in fixture["engine"].commands if c[:2] == ["network", "create"]])
        == 1
    )


def test_preparation_composes_existing_helpers_and_never_stops_control_roles(
    fixture: dict[str, Any],
) -> None:
    first = run(fixture)
    assert run(fixture) == first
    assert first["runtime_started"] is first["weights_prepared"] is True
    assert (
        first["model_ready"]
        is first["installation_ready"]
        is first["queue_resumed"]
        is False
    )
    assert '"token":' not in json.dumps(first)
    assert json.loads(base64.b64decode(first["recipe_base64"])) == {
        "services": {},
        "volumes": {},
        "networks": {},
    }
    assert fixture["identity"].call_args.args[0]["role"] == "compute"
    commands = fixture["engine"].commands
    assert not any(
        c[0] in {"stop", "start", "restart", "update", "exec"} for c in commands
    )
    native = next(c for c in commands if "advance_screening.installation_native" in c)
    assert native[native.index("--network") + 1] == "none"
    assert not any("docker.sock" in a for a in native)
    weights = next(c for c in commands if "advance_screening.compute_bootstrap" in c)
    assert (
        weights[weights.index("--network") + 1]
        == fixture["plan"].compute.project + "_access"
    )
    assert {
        v["Labels"]["io.aelev.project"]
        for v in fixture["engine"].volumes.values()
        if v["Labels"].get("io.aelev.owner") == "advance-screening"
    } == {fixture["plan"].control.project, fixture["plan"].compute.project}


def test_revoked_identity_stops_before_any_compute_material(
    fixture: dict[str, Any],
) -> None:
    fixture["identity"].side_effect = ValueError("ASC_INSTALL_SPIRE_OPERATOR_REVOKED")
    with pytest.raises(ValueError, match="REVOKED"):
        run(fixture)
    fixture["started"].assert_not_called()
    assert not any(
        "advance_screening.installation_native" in c for c in fixture["engine"].commands
    )


def test_stale_installer_fails_before_identity_changes(fixture: dict[str, Any]) -> None:
    fixture["metadata"]["sha256:" + "a" * 64]["Labels"].pop(
        "io.aelev.asc.recovery-handoff"
    )
    with pytest.raises(ValueError, match="IMAGE_UNCONFIRMED"):
        run(fixture)
    fixture["identity"].assert_not_called()


def test_failed_preparation_never_calls_facade_or_returns_ready(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Docker.task

    def task(self: Docker, **kwargs: Any) -> bytes:
        if kwargs["module"] == "advance_screening.compute_bootstrap":
            raise ValueError("ASC_INSTALL_TASK_UNCONFIRMED")
        return original(self, **kwargs)

    monkeypatch.setattr(Docker, "task", task)
    with pytest.raises(ValueError, match="TASK_UNCONFIRMED"):
        run(fixture)
    fixture["started"].assert_not_called()


def test_channel_is_requested_after_weights_not_before(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening import installation_bootstrap_https

    fixture["document"]["bootstrap_channel"] = {"isolated": "invitation"}
    received: dict[str, Any] = {"isolated": "bootstrap"}

    def fetch(*_args: Any) -> dict[str, Any]:
        assert any(
            "advance_screening.compute_bootstrap" in command
            and "prepare-native" in command
            for command in fixture["engine"].commands
        )
        fixture["identity"].assert_not_called()
        return received

    monkeypatch.setattr(installation_bootstrap_https, "fetch", fetch)
    run(fixture)
    document = fixture["identity"].call_args.args[0]
    assert document["action"] == "import-bootstrap"
    assert document["bootstrap"] == received


def test_failed_weights_never_claims_bootstrap(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening import installation_bootstrap_https

    fixture["document"]["bootstrap_channel"] = {"isolated": "invitation"}
    fetched = Mock()
    monkeypatch.setattr(installation_bootstrap_https, "fetch", fetched)
    original = Docker.task

    def task(self: Docker, **kwargs: Any) -> bytes:
        if kwargs["module"] == "advance_screening.compute_bootstrap":
            raise ValueError("ASC_INSTALL_TASK_UNCONFIRMED")
        return original(self, **kwargs)

    monkeypatch.setattr(Docker, "task", task)
    with pytest.raises(ValueError, match="TASK_UNCONFIRMED"):
        run(fixture)
    fetched.assert_not_called()
    fixture["identity"].assert_not_called()
