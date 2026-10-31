"""Only own sealed inputs and a fixed no-socket SSO helper may be scheduled."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from test_installation_docker import IMAGE, Engine
from test_installation_plan import public_plan

from advance_screening import installation_recovery_handoff as entry
from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan


class SSOEngine(Engine):
    def __init__(self) -> None:
        super().__init__()
        self.label = "1"
        self.result: dict[str, Any] = {}
        self.payload: bytes | None = None

    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[:2] == ["image", "inspect"]:
            self.commands.append(args)
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {
                        "Labels": {"io.aelev.asc.sso-initialization": self.label}
                    },
                }
            ).encode()
        if args[0] == "ps":
            self.commands.append(args)
            return b""
        if args[0] == "run":
            self.commands.append(args)
            self.payload = payload
            return json.dumps(self.result).encode()
        return super().__call__(arguments, payload)


def setup() -> tuple[Docker, SSOEngine, dict[str, Any]]:
    plan = Plan.model_validate(public_plan())
    engine = SSOEngine()
    docker = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    for role in ("operator", "identity", "identity-admin"):
        docker.volume(role)
    engine.result = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_SSO_VERIFIED",
        "sso_provisioned": True,
        "specification_sha256": "a" * 64,
        "installation_ready": False,
        "queue_resumed": False,
    }
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "initial-sso-prepare",
        "plan": plan.public(),
    }
    return docker, engine, document


def test_action_uses_fixed_private_helper_without_socket(tmp_path: Path) -> None:
    docker, engine, document = setup()
    result = entry.run(document, docker, "test-engine", tmp_path / "operator")
    assert result == engine.result
    assert json.loads(engine.payload or b"null") == document["plan"]
    command = next(
        args
        for args in engine.commands
        if args[0] == "run" and "advance_screening.installation_sso" in args
    )
    assert command[-5:] == [
        IMAGE,
        "-m",
        "advance_screening.installation_sso",
        "--daemon-id",
        "test-engine",
    ]
    assert command[command.index("--log-driver") + 1] == "none"
    assert command[command.index("--network") + 1] == docker.resource_name("access")
    assert command[command.index("--user") + 1] == "10001:10001"
    assert not any("docker.sock" in value or "password" in value for value in command)
    mounts = [command[i + 1] for i, value in enumerate(command) if value == "--mount"]
    assert len(mounts) == 3
    assert all("type=volume" in value for value in mounts)
    assert sum(value.endswith(",readonly") for value in mounts) == 2


@pytest.mark.parametrize(
    "key,value",
    [("schema_version", True), ("owner", "foreign"), ("command", "arbitrary")],
)
def test_invalid_request_does_not_start_helper(
    tmp_path: Path, key: str, value: object
) -> None:
    docker, engine, document = setup()
    document[key] = value
    with pytest.raises(ValueError, match="SSO_REQUEST_INVALID"):
        entry.run(document, docker, "test-engine", tmp_path / "operator")
    assert not any(args[0] == "run" for args in engine.commands)


def test_old_image_is_rejected_before_operator_root_mutation(tmp_path: Path) -> None:
    docker, engine, document = setup()
    engine.label = "0"
    root = tmp_path / "operator"
    with pytest.raises(ValueError, match="HELPER_PROTOCOL_MISMATCH"):
        entry.run(document, docker, "test-engine", root)
    assert not root.exists()
    assert not any(args[0] == "run" for args in engine.commands)


@pytest.mark.parametrize(
    "key,value",
    [
        ("installation_ready", True),
        ("queue_resumed", True),
        ("schema_version", True),
        ("specification_sha256", "secret"),
    ],
)
def test_invalid_receipt_never_becomes_ready(
    tmp_path: Path, key: str, value: object
) -> None:
    docker, engine, document = setup()
    engine.result[key] = value
    with pytest.raises(ValueError, match="SSO_RECEIPT_INVALID"):
        entry.run(document, docker, "test-engine", tmp_path / "operator")


def test_initial_stage_cannot_reconfigure_migrated_installation(tmp_path: Path) -> None:
    docker, engine, document = setup()
    root = tmp_path / "operator"
    entry.run(document, docker, "test-engine", root)
    (root / "existing-preparation").mkdir()
    before = copy.deepcopy(engine.commands)
    with pytest.raises(ValueError, match="EXISTING_MIGRATION_PRESERVED"):
        entry.run(document, docker, "test-engine", root)
    assert sum(args[0] == "run" for args in engine.commands) == sum(
        args[0] == "run" for args in before
    )


@pytest.mark.parametrize(
    "change", ["network", "arguments", "mount", "readonly", "payload", "root"]
)
def test_docker_helper_scope_cannot_be_expanded(change: str) -> None:
    docker, engine, _ = setup()
    docker.network("access", internal=False)
    values: dict[str, Any] = {
        "image_id": IMAGE,
        "module": "advance_screening.installation_sso",
        "arguments": ["--daemon-id", "test-engine"],
        "payload": b"{}",
        "network_role": "access",
        "volumes": [
            (
                docker.resource_name("sso-state"),
                "sso-state",
                "/var/lib/aelev-sso-state",
                False,
            ),
            (
                docker.resource_name("identity"),
                "identity",
                "/var/lib/aelev-sso-identity",
                True,
            ),
            (
                docker.resource_name("identity-admin"),
                "identity-admin",
                "/var/lib/aelev-sso-admin",
                True,
            ),
        ],
    }
    if change == "network":
        values["network_role"] = None
    elif change == "arguments":
        values["arguments"] = ["--daemon-id", "foreign"]
    elif change == "mount":
        values["volumes"] = values["volumes"][:2]
    elif change == "readonly":
        values["volumes"][2] = (*values["volumes"][2][:3], False)
    elif change == "payload":
        values["payload"] = b"x" * 65537
    else:
        values["initialize_root"] = True
    with pytest.raises(ValueError, match="SSO_TASK_SCOPE_INVALID"):
        docker.task(**values)
    assert not any(args[0] == "run" for args in engine.commands)


def test_completed_parent_requests_only_verification(tmp_path: Path) -> None:
    docker, engine, document = setup()
    root = tmp_path / "operator"
    result = entry.run(document, docker, "test-engine", root)
    assert entry.run(document, docker, "test-engine", root) == result
    tasks = [
        args
        for args in engine.commands
        if args[0] == "run" and "advance_screening.installation_sso" in args
    ]
    assert len(tasks) == 2
    assert "--verify-only" not in tasks[0]
    assert tasks[1][-1] == "--verify-only"


def test_completed_state_volume_is_never_recreated(tmp_path: Path) -> None:
    docker, engine, document = setup()
    root = tmp_path / "operator"
    entry.run(document, docker, "test-engine", root)
    del engine.volumes[docker.resource_name("sso-state")]
    before = copy.deepcopy(engine.commands)
    with pytest.raises(ValueError, match="FOREIGN_DOCKER_RESOURCE"):
        entry.run(document, docker, "test-engine", root)
    assert sum(args[:2] == ["volume", "create"] for args in engine.commands) == sum(
        args[:2] == ["volume", "create"] for args in before
    )
    assert sum(args[0] == "run" for args in engine.commands) == sum(
        args[0] == "run" for args in before
    )
