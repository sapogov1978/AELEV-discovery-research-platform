"""The helper has one writable owner volume and no administrative credentials."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan

from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan
from advance_screening.json_codec import encode

IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def fixture(monkeypatch: pytest.MonkeyPatch) -> tuple[Docker, dict[str, Any], Mock]:
    plan = Plan.model_validate(public_plan())
    owner = Docker(
        plan.control.project,
        plan.installation_id,
        "isolated-engine",
        executor=Mock(
            return_value=encode({"ID": "isolated-engine", "OSType": "linux"})
        ),
    )
    owner.inspect = Mock(
        return_value={
            "Id": IMAGE,
            "Config": {"Labels": {"io.aelev.asc.compute-binding": "1"}},
        }
    )
    owner.require_owned = Mock()
    owner.spire_resource = Mock()
    task = Mock(return_value=b"{}")
    monkeypatch.setattr(owner, "_task_execute", task)
    args = dict(
        image_id=IMAGE,
        module="advance_screening.installation_compute_connection",
        arguments=["--agent-project", plan.agent_project("control")],
        network_role="access",
        payload=encode(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "plan": plan.public(),
                "daemon_id": "isolated-engine",
                "release_digest": "sha256:" + "b" * 64,
            }
        ),
        volumes=[
            (
                owner.resource_name("database"),
                "database",
                "/run/secrets/database",
                True,
            ),
            (
                owner.resource_name("model-release"),
                "model-release",
                "/var/lib/aelev-model-release",
                True,
            ),
            (
                owner.resource_name("qwen-client"),
                "qwen-client",
                "/var/lib/aelev-asc-client",
                False,
            ),
            (
                plan.agent_project("control") + "_svid",
                "svid",
                "/var/lib/aelev-asc-client/qwen/svid",
                True,
            ),
        ],
    )
    return owner, args, task


def test_fixed_mounts_keep_identity_and_database_readonly(
    fixture: tuple[Docker, dict[str, Any], Mock],
) -> None:
    owner, args, task = fixture
    assert owner.task(**args) == b"{}"
    command: list[str] = task.call_args.args[0]
    assert command[command.index("--user") + 1] == "10001:10001"
    mounts = [command[i + 1] for i, value in enumerate(command) if value == "--mount"]
    assert (
        len(mounts) == 4
        and sum(not mount.endswith(",readonly") for mount in mounts) == 1
    )
    assert all("docker.sock" not in mount for mount in mounts)
    assert "--cap-add" not in command


@pytest.mark.parametrize(
    "defect",
    [
        "identity-write",
        "database-write",
        "other-agent",
        "network",
        "routes",
        "extra-volume",
    ],
)
def test_changed_scope_cannot_launch_helper(
    fixture: tuple[Docker, dict[str, Any], Mock], defect: str
) -> None:
    owner, args, _ = fixture
    if defect == "identity-write":
        args["volumes"][3] = (*args["volumes"][3][:3], False)
    elif defect == "database-write":
        args["volumes"][0] = (*args["volumes"][0][:3], False)
    elif defect == "other-agent":
        args["arguments"][1] = "foreign-agent"
    elif defect == "network":
        args["network_role"] = None
    elif defect == "routes":
        args["routes"] = {"foreign.invalid": "host-gateway"}
    else:
        args["volumes"].append(("foreign", "foreign", "/var/lib/aelev-foreign", True))
    with pytest.raises(ValueError, match="COMPUTE_CONNECTION_"):
        owner.task(**args)
    owner._task_execute.assert_not_called()  # type: ignore[attr-defined]
