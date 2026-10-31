"""Cold-copy admission requires exact stopped sole writers, not an idle UI."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from test_installation_inventory import fixture as instances

from advance_screening import installation_state as state
from advance_screening import installation_state_backup as operator
from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import collect
from advance_screening.json_codec import encode

IMAGE = "sha256:" + "a" * 64


def fixture() -> tuple[Mock, dict[str, Any], dict[str, Any]]:
    source, request, records, _ = instances()
    for role, (source_role, target) in state.ROLES.items():
        row = next(
            r for r in records.values() if r["Name"] == "/existing-" + source_role
        )
        row["Mounts"].append(
            {
                "Type": "volume",
                "Name": "previous_" + role,
                "Destination": target,
                "RW": True,
            }
        )
    inventory = collect(source, request)
    volumes = {}
    for role, (source_role, _) in state.ROLES.items():
        row = next(
            r for r in records.values() if r["Name"] == "/existing-" + source_role
        )
        row["State"].update(
            {
                "Running": False,
                "Status": "exited",
                "ExitCode": 0,
                "Error": "",
                "FinishedAt": "2026-10-21T12:00:00Z",
            }
        )
        row["HostConfig"]["RestartPolicy"] = {"Name": "no", "MaximumRetryCount": 0}
        volumes["previous_" + role] = {
            "Name": "previous_" + role,
            "Driver": "local",
            "Scope": "local",
            "Options": None,
            "CreatedAt": "2026-10-16T05:25:04Z",
            "Labels": {
                "com.docker.compose.project": "previous",
                "com.docker.compose.volume": role,
            },
        }
    docker = Mock(
        spec=Docker, project=source.project, installation_id=source.installation_id
    )

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        if kind == "image":
            return {
                "Id": name,
                "Config": {"Labels": {"io.aelev.asc.state-archive-helper": "1"}},
            }
        return copy.deepcopy((volumes if kind == "volume" else records).get(name))

    docker.inspect.side_effect = inspect

    def consumers(name: str) -> list[str]:
        return [
            row["Id"]
            for row in records.values()
            if any(
                m.get("Name") == name for m in cast(list[dict[str, Any]], row["Mounts"])
            )
        ]

    def labels(role: str) -> dict[str, str]:
        return Docker.labels(cast(Docker, docker), role)

    docker.volume_consumers.side_effect = consumers
    docker.labels.side_effect = labels
    docker.json.return_value = {"ID": "test-engine", "OSType": "linux"}
    docker.volume.return_value = "existing-discovery_state-backup"
    return docker, inventory, records


def writer(records: dict[str, Any]) -> dict[str, Any]:
    return next(
        r for r in records.values() if r["Name"] == "/existing-status-publisher"
    )


def test_proof_freezes_both_stopped_generations_using_only_metadata() -> None:
    docker, inventory, records = fixture()
    before = copy.deepcopy(records)
    result = state.quiesced(docker, inventory)
    assert set(result) == set(state.ROLES)
    assert all(value["restart_count"] == 3 for value in result.values())
    assert result["status-data"]["finished_at"] == "2026-10-21T12:00:00Z"
    assert before == records
    assert {call[0] for call in docker.method_calls} <= {"inspect", "volume_consumers"}


@pytest.mark.parametrize(
    "defect",
    [
        "running",
        "paused",
        "restarting",
        "oom",
        "exit",
        "error",
        "policy",
        "image",
        "command",
        "restart_count",
        "started_at",
        "finished_at",
        "shared",
        "role",
        "missing",
    ],
)
def test_unsafe_or_changed_writer_never_gets_a_copy_task(defect: str) -> None:
    docker, inventory, records = fixture()
    row = writer(records)
    if defect in {"running", "paused", "restarting", "oom"}:
        row["State"][{"oom": "OOMKilled"}.get(defect, defect.title())] = True
    elif defect == "exit":
        row["State"]["ExitCode"] = 137
    elif defect == "error":
        row["State"]["Error"] = "failure"
    elif defect == "policy":
        row["HostConfig"]["RestartPolicy"] = {
            "Name": "unless-stopped",
            "MaximumRetryCount": 0,
        }
    elif defect == "image":
        row["Image"] = "sha256:" + "f" * 64
    elif defect == "command":
        row["Config"]["Cmd"] = ["unexpected"]
    elif defect == "restart_count":
        row["RestartCount"] += 1
    elif defect == "started_at":
        row["State"]["StartedAt"] = "2026-10-21T11:00:00Z"
    elif defect == "finished_at":
        row["State"]["FinishedAt"] = "0001-01-01T00:00:00Z"
    elif defect == "shared":
        docker.volume_consumers.side_effect = None
        docker.volume_consumers.return_value = [row["Id"], "e" * 64]
    elif defect == "role":
        row["Config"]["Labels"][
            "com.docker.compose.service"
        ] = "advance-screening-other"
    else:
        del records[row["Id"]]
    with pytest.raises(ValueError, match="ASC_INSTALL_"):
        state.quiesced(docker, inventory)
    assert not docker.task.called and not docker.volume.called


def proof(docker: Mock, inventory: dict[str, Any], role: str) -> dict[str, Any]:
    source_digest = hashlib.sha256(
        encode(state.quiesced(docker, inventory)[role])
    ).hexdigest()
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "generation_sha256": hashlib.sha256(
            encode(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "source_role": role,
                    "source_generation": source_digest,
                }
            )
        ).hexdigest(),
        "archive": {"file": "snapshot-1.tar", "bytes": 10240, "sha256": "a" * 64},
        "source": {"entries": 7, "bytes": 256, "sha256": "b" * 64},
        "runtime_switched": False,
    }


def test_docker_helper_is_fixed_no_network_no_socket_readonly_source() -> None:
    docker, inventory, _ = fixture()
    expected = proof(docker, inventory, "status-data")
    docker._task_execute = Mock(return_value=encode(expected))
    assert (
        Docker.state_backup(
            cast(Docker, docker),
            inventory,
            role="status-data",
            image_id=IMAGE,
            daemon_id="test-engine",
        )
        == expected
    )
    command = docker._task_execute.call_args.args[0]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--user") + 1] == "10001:10001"
    assert command.count("--mount") == 2
    assert (
        "type=volume,source=previous_status-data,target=/var/lib/aelev-state-source,readonly"
        in command
    )
    assert (
        "type=volume,source=existing-discovery_state-backup,target=/var/lib/aelev-state-backup"
        in command
    )
    assert not any("docker.sock" in value for value in command)
    assert docker.task.call_args.kwargs["initialize_root"] is True


@pytest.mark.parametrize(
    "defect",
    [
        "owner",
        "schema_version",
        "generation_sha256",
        "archive",
        "source",
        "runtime_switched",
    ],
)
def test_helper_report_is_not_trusted_as_just_success(defect: str) -> None:
    docker, inventory, _ = fixture()
    expected = proof(docker, inventory, "status-data")
    expected[defect] = None
    docker._task_execute = Mock(return_value=encode(expected))
    with pytest.raises(ValueError, match="REPORT_CHANGED"):
        Docker.state_backup(
            cast(Docker, docker),
            inventory,
            role="status-data",
            image_id=IMAGE,
            daemon_id="test-engine",
        )


def test_operator_repeat_freezes_image_and_does_not_change_native_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker, inventory, records = fixture()
    # Root reservation remains the real owner journal on test files; only its
    # Docker-volume ownership query is a fixture, as in other operator tests.
    from advance_screening import installation_operator
    from advance_screening.installation_client import reserve_root

    def reserve(_docker: Docker, _daemon: str, root: Path) -> Path:
        return reserve_root(root, "installer-control", inventory["installation_id"])

    monkeypatch.setattr(installation_operator, "reserve", reserve)

    def run(
        inv: dict[str, Any], *, role: str, image_id: str, daemon_id: str
    ) -> dict[str, Any]:
        assert image_id == IMAGE and daemon_id == "test-engine"
        return proof(docker, inv, role)

    docker.state_backup.side_effect = run
    before = copy.deepcopy(records)
    first = operator.backup(
        cast(Docker, docker), inventory, IMAGE, "test-engine", tmp_path / "operator"
    )
    assert (
        operator.backup(
            cast(Docker, docker), inventory, IMAGE, "test-engine", tmp_path / "operator"
        )
        == first
    )
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        operator.backup(
            cast(Docker, docker),
            inventory,
            "sha256:" + "c" * 64,
            "test-engine",
            tmp_path / "operator",
        )
    assert docker.state_backup.call_count == 4
    assert records == before
    assert first["queue_resumed"] is False and first["runtime_switched"] is False
