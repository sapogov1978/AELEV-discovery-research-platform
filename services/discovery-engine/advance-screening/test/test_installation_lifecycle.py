"""Retained predecessors and first-start intents never become a restart loop."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from test_installation_bindings import fixture as bindings_fixture
from test_installation_networks import network_fixture
from test_installation_state_quiescence import fixture as source_fixture

from advance_screening import installation_container_api as api
from advance_screening.installation_bindings import derive
from advance_screening.installation_docker import Docker
from advance_screening.installation_files import atomic
from advance_screening.installation_inventory import container
from advance_screening.installation_lifecycle import START_ORDER, Lifecycle
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import artifacts
from advance_screening.installation_scope import ROLES
from advance_screening.installation_state import capture
from advance_screening.json_codec import encode


def quiet(_stage: str) -> None:
    pass


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    docker, inventory, records = source_fixture()
    original_inspect = docker.inspect.side_effect
    stopped: dict[str, Any] = {}
    for role in ROLES:
        row = next(r for r in records.values() if r["Name"] == "/existing-" + role)
        row["State"].update(
            Running=False,
            Status="exited",
            ExitCode=0,
            Error="",
            FinishedAt="2026-10-21T12:00:00Z",
        )
        row["HostConfig"]["RestartPolicy"] = {"Name": "no", "MaximumRetryCount": 0}
        row["Config"]["Labels"]["com.docker.compose.config-hash"] = "b" * 64
        stopped[role] = {
            **container(
                row,
                {"role": role, "container_id": row["Id"], "image_id": row["Image"]},
                docker.project,
                stopped=True,
            ),
            "finished_at": row["State"]["FinishedAt"],
            "config_hash": "b" * 64,
        }
    volumes = capture(docker, inventory)
    plan, old, ui, raw = bindings_fixture()
    public = plan.public()
    public["control"]["project"] = docker.project
    plan = Plan.model_validate(public)
    old["source_project"] = docker.project
    for row in old["containers"]:
        row["name"] = stopped[row["role"]]["name"]
    network_proof = network_fixture()
    projection = derive(old, ui, raw, {}, volumes, network_proof)
    selected: dict[str, str] = dict.fromkeys(
        ("runtime", "ui", "sender", "installer"), "sha256:" + "c" * 64
    )
    files, _ = artifacts(plan, existing=projection, selected_images=selected)
    model = json.loads(files["control.compose.json"])
    generation = "d" * 64
    for role in ROLES:
        model["services"]["advance-screening-" + role]["labels"][
            "io.aelev.deployment"
        ] = generation
    root = tmp_path / "activation"
    root.mkdir(mode=0o700)
    atomic(root / "runtime.compose.json", encode(model))
    actor = Lifecycle(
        cast(Docker, docker), root, "test-engine", generation, model, stopped, volumes
    )
    actors = [actor]
    base = {
        "Labels": {
            "io.aelev.asc.activation-probe": "1",
            "io.aelev.asc.control-model-independent": "1",
            "io.aelev.asc.state-archive-helper": "1",
            "io.aelev.asc.deployment-workflow": "1",
        },
        "Env": ["PATH=/usr/local/bin"],
        "User": "10001:10001",
        "Entrypoint": [],
        "Cmd": [],
    }
    events: list[tuple[str, str]] = []
    fail: dict[str, bool] = {}

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        if kind == "container":
            return copy.deepcopy(
                next(
                    (
                        r
                        for r in records.values()
                        if r["Id"] == name or r["Name"].removeprefix("/") == name
                    ),
                    None,
                )
            )
        if kind == "image":
            return {"Id": name, "Config": copy.deepcopy(base)}
        if kind == "network":
            return copy.deepcopy(network_proof["networks"].get(name, {"Name": name}))
        if name in {v["name"] for v in volumes.values()}:
            return original_inspect(kind, name)
        return {"Name": name}

    docker.inspect.side_effect = inspect

    def hash_recipe(_path: Path, role: str) -> bytes:
        return (
            "advance-screening-"
            + role
            + " "
            + hashlib.sha256(
                encode(actors[0].recipe["services"]["advance-screening-" + role])
            ).hexdigest()
        ).encode()

    docker.recipe_hash.side_effect = hash_recipe

    def execute(arguments: list[str], _payload: bytes | None) -> bytes:
        action, identifier = arguments[1:3]
        row = records[identifier]
        role = row["Config"]["Labels"]["com.docker.compose.service"].removeprefix(
            "advance-screening-"
        )
        events.append((action, role))
        if fail.pop("before_" + action, False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        if action == "rename":
            row["Name"] = "/" + arguments[3]
        else:
            assert action == "start" and row["State"]["Status"] == "created"
            row["State"].update(
                Running=True,
                Status="running",
                StartedAt="2026-10-22T12:00:01Z",
                Health={"Status": "healthy"},
            )
        if fail.pop("after_" + action, False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        return identifier.encode()

    docker._execute = Mock(side_effect=execute)

    def rename(row: dict[str, Any], gen: str) -> None:
        Docker.rename_predecessor(cast(Docker, docker), row, gen)

    def first_start(ident: str, role: str, image: str, gen: str) -> None:
        Docker.first_start(cast(Docker, docker), ident, role, image, gen)

    docker.rename_predecessor.side_effect = rename
    docker.first_start.side_effect = first_start

    def create(
        name: str,
        spec: dict[str, Any],
        _project: str,
        _installation: str,
        *,
        preserved_networks: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        assert preserved_networks
        role = spec["Labels"]["com.docker.compose.service"].removeprefix(
            "advance-screening-"
        )
        assert all(
            records[r["container_id"]]["Name"] == "/" + actors[0].retired_name(k)
            for k, r in stopped.items()
        )
        assert not any(r["State"]["Running"] for r in records.values())
        assert not any(r["Name"] == "/" + name for r in records.values())
        events.append(("create", role))
        if fail.pop("before_create", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        identifier = f"{len(records) + 100:064x}"
        config = copy.deepcopy(base)
        config.update(
            {
                k: copy.deepcopy(v)
                for k, v in spec.items()
                if k not in {"HostConfig", "NetworkingConfig", "Image"}
            }
        )
        settings = dict(s.split("=", 1) for s in base["Env"])
        settings.update(dict(s.split("=", 1) for s in spec["Env"]))
        config["Env"] = [k + "=" + v for k, v in settings.items()]
        records[identifier] = {
            "Id": identifier,
            "Image": spec["Image"],
            "Name": "/" + name,
            "Created": "2026-10-22T12:00:00Z",
            "Config": config,
            "HostConfig": copy.deepcopy(spec["HostConfig"]),
            "RestartCount": 0,
            "State": {
                "Status": "created",
                "Running": False,
                "Paused": False,
                "Restarting": False,
                "OOMKilled": False,
                "StartedAt": "0001-01-01T00:00:00Z",
            },
            "Mounts": [
                {
                    "Type": m["Type"],
                    "Name": m["Source"],
                    "Destination": m["Target"],
                    "RW": not m["ReadOnly"],
                }
                for m in spec["HostConfig"]["Mounts"]
            ],
            "NetworkSettings": {
                "Networks": spec["NetworkingConfig"]["EndpointsConfig"] or {"none": {}}
            },
        }
        if not spec["HostConfig"]["Tmpfs"]:
            records[identifier]["HostConfig"]["Tmpfs"] = None
        if fail.pop("after_create", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        return {"Id": identifier, "Warnings": []}

    monkeypatch.setattr(api, "create", create)
    return dict(
        actor=actor,
        docker=docker,
        records=records,
        events=events,
        fail=fail,
        old=stopped,
        root=root,
        actors=actors,
        network_proof=network_proof,
        base=base,
    )


@pytest.mark.parametrize("defect", ["same-name-new-id", "changed-parameters"])
def test_network_drift_blocks_activation_before_any_container_action(
    fixture: dict[str, Any],
    defect: str,
) -> None:
    record = fixture["network_proof"]["networks"]["provider-kafka"]
    if defect == "same-name-new-id":
        record["Id"] = "f" * 64
    else:
        record["Internal"] = True
    with pytest.raises(ValueError, match="SOURCE_NETWORK_CHANGED"):
        fixture["actor"].check_recipe()
    assert not fixture["events"]


def test_retained_sources_all_created_before_first_start_and_inert_repeat(
    fixture: dict[str, Any],
) -> None:
    actor = fixture["actor"]
    stages: list[str] = []
    result = actor.run(stages.append)
    assert stages == ["quiesced"]
    assert [a for a, _ in fixture["events"]] == ["rename"] * 9 + ["create"] * 9 + [
        "start"
    ] * 9
    assert [r for a, r in fixture["events"] if a == "start"] == list(START_ORDER)
    before = copy.deepcopy(fixture["records"])
    assert actor.run(stages.append) == result
    assert stages == ["quiesced", "running"] and before == fixture["records"]
    assert len(fixture["events"]) == 27
    assert all(row["container_id"] != row["previous_id"] for row in result.values())
    assert all(
        fixture["records"][row["previous_id"]]["RestartCount"] == 3
        for row in result.values()
    )
    assert all(
        fixture["records"][row["container_id"]]["HostConfig"]["RestartPolicy"]
        == {"Name": "no", "MaximumRetryCount": 0}
        for row in result.values()
    )


@pytest.mark.parametrize("action", ["rename", "create", "start"])
def test_lost_ack_reconciles_exact_result_without_redispatch(
    fixture: dict[str, Any], action: str
) -> None:
    fixture["fail"]["after_" + action] = True
    with pytest.raises(ValueError, match="DEADLINE"):
        fixture["actor"].run(quiet)
    fixture["actor"].run(quiet)
    assert sum(a == action for a, _ in fixture["events"]) == 9


def test_three_confirmed_failed_rename_dispatches_do_not_get_a_fourth(
    fixture: dict[str, Any],
) -> None:
    for _ in range(3):
        fixture["fail"]["before_rename"] = True
        with pytest.raises(ValueError, match="DEADLINE"):
            fixture["actor"].run(quiet)
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        fixture["actor"].run(quiet)
    assert len(fixture["events"]) == 3


def test_completed_new_process_is_never_started_again(fixture: dict[str, Any]) -> None:
    result = fixture["actor"].run(quiet)
    row = fixture["records"][result["worker"]["container_id"]]
    row["State"].update(Running=False, Status="exited")
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="REPLACEMENT_STOPPED"):
        fixture["actor"].run(quiet)
    assert len(fixture["events"]) == count


def test_native_engine_null_empty_tmpfs_is_not_drift_but_added_mount_is(
    fixture: dict[str, Any],
) -> None:
    actor = fixture["actor"]
    actor.recipe["services"]["advance-screening-worker"]["tmpfs"] = []
    raw = encode(actor.recipe)
    actor.sha256 = hashlib.sha256(raw).hexdigest()
    atomic(actor.path, raw)
    result = actor.run(quiet)
    row = fixture["records"][result["worker"]["container_id"]]
    assert row["HostConfig"]["Tmpfs"] is None
    actor.run(quiet)
    row["HostConfig"]["Tmpfs"] = {"/unexpected": "rw"}
    with pytest.raises(ValueError, match="REPLACEMENT_CHANGED"):
        actor.run(quiet)


@pytest.mark.parametrize(
    "field,key", [("entrypoint", "Entrypoint"), ("command", "Cmd"), ("user", "User")]
)
def test_null_inherits_image_during_replacement_and_drift_still_blocks(
    fixture: dict[str, Any], field: str, key: str
) -> None:
    actor = fixture["actor"]
    service = actor.recipe["services"]["advance-screening-api"]
    service[field] = None
    fixture["base"][key] = "10001:10001" if key == "User" else ["inherited-image"]
    raw = encode(actor.recipe)
    actor.sha256 = hashlib.sha256(raw).hexdigest()
    atomic(actor.path, raw)
    result = actor.run(quiet)
    row = fixture["records"][result["api"]["container_id"]]
    assert row["Config"][key] == fixture["base"][key]
    actor.run(quiet)
    row["Config"][key] = "0:0" if key == "User" else ["unexpected"]
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="REPLACEMENT_CHANGED"):
        actor.run(quiet)
    assert len(fixture["events"]) == count


@pytest.mark.parametrize(
    "field,key", [("entrypoint", "Entrypoint"), ("command", "Cmd")]
)
def test_explicit_empty_replacement_command_does_not_inherit_image(
    fixture: dict[str, Any], field: str, key: str
) -> None:
    actor = fixture["actor"]
    actor.recipe["services"]["advance-screening-api"][field] = []
    fixture["base"][key] = ["inherited-image"]
    raw = encode(actor.recipe)
    actor.sha256 = hashlib.sha256(raw).hexdigest()
    atomic(actor.path, raw)
    result = actor.run(quiet)
    row = fixture["records"][result["api"]["container_id"]]
    assert row["Config"][key] == []


@pytest.mark.parametrize(
    "defect", [None, "production", "SSL", "target", "writable", "foreign"]
)
def test_only_local_plaintext_kafka_gets_an_owned_empty_placeholder(
    fixture: dict[str, Any], defect: str | None
) -> None:
    actor, docker = fixture["actor"], fixture["docker"]
    service = actor.recipe["services"]["advance-screening-consumer"]
    service["environment"].update(
        AELEV_ASC_ENVIRONMENT="production" if defect == "production" else "local",
        AELEV_ASC_KAFKA_SECURITY_PROTOCOL="SSL" if defect == "SSL" else "PLAINTEXT",
    )
    mount = next(m for m in service["volumes"] if m["target"] == "/run/secrets/kafka")
    name = actor.recipe["volumes"][mount["source"]]["name"]
    docker.resource_name.return_value = name if defect != "foreign" else "other_kafka"
    if defect == "target":
        mount["target"] = "/unexpected"
    if defect == "writable":
        mount["read_only"] = False
    raw = encode(actor.recipe)
    actor.sha256 = hashlib.sha256(raw).hexdigest()
    atomic(actor.path, raw)
    previous = docker.inspect.side_effect
    created: list[str] = []

    def inspect_volume(kind: str, reference: str) -> dict[str, Any] | None:
        if kind == "volume" and reference == name and not created:
            return None
        return cast(dict[str, Any] | None, previous(kind, reference))

    def create_volume(role: str) -> str:
        assert role == "kafka"
        created.append(role)
        return name

    docker.inspect.side_effect = inspect_volume
    docker.volume.side_effect = create_volume
    if defect is None:
        actor.run(quiet)
        actor.run(quiet)
        assert created == ["kafka"]
    else:
        with pytest.raises(ValueError, match="ACTIVATION_VOLUME_MISSING"):
            actor.run(quiet)
        assert not created


@pytest.mark.parametrize(
    "defect",
    ["old-restart", "mount", "subpath", "policy", "health-command", "label", "recipe"],
)
def test_drift_does_not_recreate_or_restart(
    fixture: dict[str, Any], defect: str
) -> None:
    result = fixture["actor"].run(quiet)
    row = fixture["records"][result["worker"]["container_id"]]
    if defect == "old-restart":
        fixture["records"][result["worker"]["previous_id"]]["State"]["Running"] = True
    elif defect == "mount":
        row["Mounts"][0]["RW"] = True
    elif defect == "subpath":
        mount = next(
            m for m in row["HostConfig"]["Mounts"] if m["Target"] == "/run/qwen"
        )
        mount["VolumeOptions"]["Subpath"] = "wrong"
    elif defect == "policy":
        row["HostConfig"]["RestartPolicy"] = {"Name": "always", "MaximumRetryCount": 0}
    elif defect == "health-command":
        row["Config"]["Healthcheck"]["Test"] = ["CMD", "true"]
    elif defect == "label":
        row["Config"]["Labels"]["io.aelev.deployment"] = "e" * 64
    else:
        atomic(fixture["root"] / "runtime.compose.json", b"{}")
    count = len(fixture["events"])
    with pytest.raises(ValueError):
        fixture["actor"].run(quiet)
    assert len(fixture["events"]) == count
