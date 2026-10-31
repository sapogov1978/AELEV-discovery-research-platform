"""Initial facade start reconciles lost ACKs without adopting or restarting."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from test_installation_container_api import fixture as service_fixture

from advance_screening import installation_compute_runtime as runtime
from advance_screening.installation_docker import Docker
from advance_screening.json_codec import encode

IMAGE = "sha256:" + "a" * 64
INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
PROJECT = "asc-proof"
GENERATION = "c" * 64
IDENTIFIER = "b" * 64


class Engine:
    def __init__(self) -> None:
        self.container: dict[str, Any] | None = None
        self.created = 0
        self.started = 0
        self.lost_create = False
        self.lost_start = False
        self.no_start = False
        self.image: dict[str, Any] = {
            "Id": IMAGE,
            "Config": {
                "Labels": {"io.aelev.asc.compute-bootstrap": "1"},
                "Env": ["PATH=/usr/bin"],
                "User": "10001:10001",
                "WorkingDir": "/opt/aelev",
            },
        }

    def execute(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        assert payload is None
        args = list(arguments)
        if args[0] == "info":
            return encode({"ID": "fixture", "OSType": "linux"})
        if args[0] == "compose":
            assert args[-3:] == ["config", "--hash", runtime.SERVICE]
            return (runtime.SERVICE + " " + "d" * 64 + "\n").encode()
        if args[:2] == ["container", "start"]:
            assert args[-1] == IDENTIFIER and self.container is not None
            self.started += 1
            if not self.no_start:
                self.container["State"] = {"Status": "running", "Running": True}
            if self.lost_start or self.no_start:
                raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
            return b""
        raise AssertionError(args)

    def inspect(self, kind: str, _name: str) -> dict[str, Any] | None:
        return self.image if kind == "image" else self.container

    def create(
        self,
        name: str,
        spec: dict[str, Any],
        project: str,
        installation: str,
        *,
        compute: bool = False,
    ) -> dict[str, Any]:
        assert compute and project == PROJECT and installation == INSTALLATION
        self.created += 1
        host = copy.deepcopy(spec["HostConfig"])
        base = copy.deepcopy(self.image["Config"])
        config = {
            **base,
            **{
                k: v
                for k, v in spec.items()
                if k not in {"Image", "HostConfig", "NetworkingConfig", "Labels", "Env"}
            },
        }
        config["Labels"] = {**base["Labels"], **spec["Labels"]}
        config["Env"] = base["Env"] + spec["Env"]
        self.container = {
            "Id": IDENTIFIER,
            "Name": "/" + name,
            "Image": IMAGE,
            "Config": config,
            "HostConfig": host,
            "Mounts": [
                {
                    "Type": "volume",
                    "Name": m["Source"],
                    "Destination": m["Target"],
                    "RW": not m["ReadOnly"],
                }
                for m in host["Mounts"]
            ],
            "NetworkSettings": {
                "Networks": spec["NetworkingConfig"]["EndpointsConfig"]
            },
            "RestartCount": 0,
            "State": {"Status": "created", "Running": False},
        }
        if self.lost_create:
            raise ValueError("ASC_INSTALL_CONTAINER_CREATE_UNCONFIRMED")
        return {"Id": IDENTIFIER}


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    service, model, _labels = service_fixture()
    service["restart"] = "on-failure:3"
    service["labels"] = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": INSTALLATION,
        "io.aelev.project": PROJECT,
        "io.aelev.role": runtime.SERVICE,
    }
    model["services"] = {runtime.SERVICE: service}
    (tmp_path / "compute.compose.json").write_bytes(encode(model))
    (tmp_path / "compute.compose.json").chmod(0o600)
    engine = Engine()
    docker = Docker(PROJECT, INSTALLATION, "fixture", executor=engine.execute)
    monkeypatch.setattr(docker, "inspect", engine.inspect)
    monkeypatch.setattr(runtime.api, "create", engine.create)
    return dict(engine=engine, docker=docker, root=tmp_path, model=model)


def run(value: dict[str, Any]) -> dict[str, Any]:
    return runtime.start(
        value["docker"], "fixture", value["root"], value["model"], GENERATION
    )


def test_initial_and_repeated_run_are_same_created_object(
    fixture: dict[str, Any],
) -> None:
    first = run(fixture)
    assert first == run(fixture)
    assert first["runtime_started"] is True and first["model_ready"] is False
    assert (
        first["name"] == fixture["model"]["services"][runtime.SERVICE]["container_name"]
    )
    assert fixture["engine"].created == fixture["engine"].started == 1


def test_public_recovery_policy_keeps_the_same_runtime_and_native_history(
    fixture: dict[str, Any],
) -> None:
    service = fixture["model"]["services"][runtime.SERVICE]
    service["labels"]["io.aelev.recovery.registration"] = "unguarded-automatic-v1"
    (fixture["root"] / "compute.compose.json").write_bytes(encode(fixture["model"]))
    first = run(fixture)
    container = fixture["engine"].container
    container["HostConfig"]["RestartPolicy"] = {"Name": "no", "MaximumRetryCount": 0}
    container["RestartCount"] = 19
    assert run(fixture) == first
    assert container["RestartCount"] == 19
    assert fixture["engine"].created == fixture["engine"].started == 1


def test_null_entrypoint_inherits_image_and_repeat_verifies_same_process(
    fixture: dict[str, Any],
) -> None:
    fixture["engine"].image["Config"]["Entrypoint"] = ["python"]
    fixture["model"]["services"][runtime.SERVICE]["entrypoint"] = None
    (fixture["root"] / "compute.compose.json").write_bytes(encode(fixture["model"]))
    first = run(fixture)
    assert first == run(fixture)
    assert fixture["engine"].container["Config"]["Entrypoint"] == ["python"]
    assert fixture["engine"].created == fixture["engine"].started == 1


@pytest.mark.parametrize("phase", ["create", "start"])
def test_lost_ack_reconciles_effect_without_second_action(
    fixture: dict[str, Any], phase: str
) -> None:
    setattr(fixture["engine"], "lost_" + phase, True)
    with pytest.raises(ValueError):
        run(fixture)
    assert run(fixture)["runtime_started"] is True
    assert fixture["engine"].created == fixture["engine"].started == 1


def test_ambiguous_start_without_observed_effect_is_not_retried(
    fixture: dict[str, Any],
) -> None:
    fixture["engine"].no_start = True
    with pytest.raises(ValueError):
        run(fixture)
    with pytest.raises(ValueError, match="AMBIGUOUS_OPERATION_REQUIRES_REVIEW"):
        run(fixture)
    assert fixture["engine"].started == 1


@pytest.mark.parametrize(
    "change", ["stopped", "budget", "image", "mount", "privileged", "env"]
)
def test_drift_and_manual_stop_never_trigger_restart(
    fixture: dict[str, Any], change: str
) -> None:
    run(fixture)
    value = fixture["engine"].container
    if change == "stopped":
        value["State"] = {"Status": "exited", "Running": False}
    elif change == "budget":
        value["RestartCount"] = 4
    elif change == "image":
        value["Image"] = "sha256:" + "f" * 64
    elif change == "mount":
        value["Mounts"][0]["Name"] = "foreign"
    elif change == "env":
        value["Config"]["Env"].append("FOREIGN=1")
    else:
        value["HostConfig"]["Privileged"] = True
    with pytest.raises(ValueError):
        run(fixture)
    assert fixture["engine"].started == 1


def test_unowned_existing_container_is_not_adopted(fixture: dict[str, Any]) -> None:
    fixture["engine"].container = {"Id": IDENTIFIER}
    with pytest.raises(ValueError, match="EXISTING_RUNTIME_PRESERVED"):
        run(fixture)
    assert fixture["engine"].created == fixture["engine"].started == 0


def test_real_recipe_change_is_closed_before_create(fixture: dict[str, Any]) -> None:
    (fixture["root"] / "compute.compose.json").write_text(json.dumps({}))
    with pytest.raises(ValueError, match="RECIPE_CHANGED"):
        run(fixture)
    assert fixture["engine"].created == fixture["engine"].started == 0
