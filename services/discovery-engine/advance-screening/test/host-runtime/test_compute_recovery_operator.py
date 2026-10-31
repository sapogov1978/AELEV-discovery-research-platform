"""The compute installer delegates one exact target to the public provider."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_container_compute as entry
import asc_host_recovery as recovery

IMAGE = "sha256:" + "a" * 64
REFERENCE = "aelev/recovery:approved@sha256:" + "b" * 64
PROJECT = "asc-compute-proof"
CONTAINER = "aelev_discovery_engine_advance_screening_compute_runtime"


def request() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "daemon_id": "local",
        "action": "register",
        "targets": [
            {
                "name": CONTAINER,
                "expected": {
                    "id": "c" * 64,
                    "image": IMAGE,
                    "project": PROJECT,
                    "service": "advance-screening-compute-runtime",
                    "config_hash": "d" * 64,
                },
            }
        ],
    }


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(recovery.platform, "system", lambda: "Linux")
    value = request()
    row = value["targets"][0]
    answer = {
        "schema_version": 1,
        "daemon_id": "local",
        "timer": {"active": True},
        "targets": {
            row["name"]: {
                "expected": row["expected"],
                "attempts": 19,
                "native_count": 1,
                "policy_limit": 0,
                "blocked": False,
                "code": "AUTOMATIC_ENABLED",
                "registration_complete": True,
                "automatic_recovery": True,
            },
        },
    }
    runner = Mock(return_value=json.dumps(answer).encode())
    client = recovery.RecoveryOperator(
        endpoint="unix:///fixture",
        daemon_id="local",
        project=PROJECT,
        cache=tmp_path / "cache",
        runner=runner,
        docker="/fixture/docker",
    )
    acquire = Mock(return_value=(IMAGE, tmp_path))
    monkeypatch.setattr(client, "acquire", acquire)
    command = Mock(
        return_value=json.dumps(
            {"Id": IMAGE, "Config": {"Labels": {"io.aelev.recovery.registration": "1"}}}
        ).encode()
    )
    monkeypatch.setattr(client, "command", command)
    return dict(
        client=client,
        acquire=acquire,
        command=command,
        runner=runner,
        request=value,
        answer=answer,
        root=tmp_path,
    )


def test_compute_registration_uses_provider_host_interface(
    fixture: dict[str, Any],
) -> None:
    case = fixture
    assert (
        case["client"].register_compute(
            case["request"], image=REFERENCE, state=case["root"] / "state"
        )
        == case["answer"]
    )
    args, payload, timeout = case["runner"].call_args.args
    assert args[-2:] == ["--endpoint", "unix:///fixture"]
    assert "recovery_host.py" in args[3]
    assert json.loads(payload) == case["request"] and timeout is None
    assert case["command"].call_count == 1


@pytest.mark.parametrize(
    "field,value", [("project", "foreign"), ("service", "api"), ("id", "short")]
)
def test_foreign_target_never_reaches_provider(
    fixture: dict[str, Any], field: str, value: str
) -> None:
    fixture["request"]["targets"][0]["expected"][field] = value
    with pytest.raises(ValueError, match="COMPUTE_SCOPE_INVALID"):
        fixture["client"].register_compute(
            fixture["request"], image=REFERENCE, state=fixture["root"]
        )
    fixture["acquire"].assert_not_called()
    fixture["runner"].assert_not_called()


def test_old_provider_cannot_initialize_a_timer(fixture: dict[str, Any]) -> None:
    fixture["command"].return_value = json.dumps(
        {"Id": IMAGE, "Config": {"Labels": {}}}
    ).encode()
    with pytest.raises(ValueError, match="REGISTRATION_UNSUPPORTED"):
        fixture["client"].register_compute(
            fixture["request"], image=REFERENCE, state=fixture["root"]
        )
    fixture["runner"].assert_not_called()


def test_common_entry_uses_compute_project_not_control_and_preserves_timer_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = request()
    row = value["targets"][0]
    client = Mock(endpoint="unix:///fixture", daemon="local", docker="/fixture/docker")
    client.command.return_value = json.dumps(
        {
            "Id": row["expected"]["id"],
            "Image": IMAGE,
            "Name": "/" + row["name"],
            "Config": {
                "Labels": {
                    "com.docker.compose.project": PROJECT,
                    "com.docker.compose.service": row["expected"]["service"],
                    "com.docker.compose.config-hash": "d" * 64,
                    "io.aelev.recovery.registration": "unguarded-automatic-v1",
                }
            },
            "State": {"Running": True, "Health": {"Status": "healthy"}},
        }
    ).encode()
    provider = Mock()
    provider.register_compute.return_value = {
        "timer": {"active": False},
        "targets": {
            row["name"]: {
                "registration_complete": True,
                "automatic_recovery": True,
                "blocked": True,
                "code": "OPERATOR_SUSPENDED",
            }
        },
    }
    factory = Mock(return_value=provider)
    monkeypatch.setattr(entry, "RecoveryOperator", factory)
    result = entry.register_recovery(
        {"recovery_image": REFERENCE},
        tmp_path,
        client,
        {"compute": {"project": PROJECT}},
        {"runtime": {**row["expected"], "name": row["name"]}},
    )
    assert factory.call_args.kwargs["project"] == PROJECT
    assert provider.register_compute.call_args.args[0] == value
    assert result["timer_active"] is False and result["blocked"] is True


def test_missing_initial_artifact_fails_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor = Mock()
    monkeypatch.setattr(entry, "ControlRecovery", actor)
    with pytest.raises(ValueError, match="PINNED_IMAGE_REQUIRED"):
        entry.container_install(
            {
                "plan": {
                    "installation_id": "75c2e784-dccd-47af-aeb7-cf5f8c627f65",
                    "compute": {"backend": "cpu", "project": PROJECT},
                    "control": {"project": "control"},
                }
            },
            tmp_path,
            {"system": "Linux"},
            {"backend": "cpu"},
            no_start=False,
        )
    actor.assert_not_called()
