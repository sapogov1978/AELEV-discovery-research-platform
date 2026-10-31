"""Fixed public SPIRE commands, exact resources and separate read-only probe."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Any

import pytest
from test_installation_identity_operator import fixture as identity_fixture
from test_installation_identity_operator import provider_volume, run

from advance_screening import installation_docker as module
from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan

REGISTERED_IDENTITY = identity_fixture


@pytest.fixture
def transport(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("identity_fixture")
    run(data)
    engine = data["engine"]
    engine.commands.clear()

    def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
        if arguments[0] == "run":
            engine.commands.append(list(arguments))
            return b""
        raw = engine(arguments, payload)
        if list(arguments[:2]) == ["volume", "create"]:
            engine.volumes[arguments[-1]].update(
                Driver="local", Scope="local", Options=None
            )
        return raw

    monkeypatch.setattr(data["docker"], "_execute", execute)
    return data


def invoke(transport: dict[str, Any], action: str) -> list[str]:
    plan = Plan.model_validate(transport["document"]["plan"])
    Docker.spire_task(
        transport["docker"],
        plan,
        role="control",
        action=action,
        operation_id=plan.installation_id,
        images={
            "installer": "sha256:" + "a" * 64,
            "spire_runtime": "sha256:" + "b" * 64,
            "spire_operator": "sha256:" + "c" * 64,
        },
        daemon_id="test-engine",
    )
    return [c for c in transport["engine"].commands if c[0] == "run"][-1]


def test_authorize_uses_only_public_installer_capabilities(
    transport: dict[str, Any],
) -> None:
    args = invoke(transport, "authorize")
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("-m") + 1 : args.index("-m") + 3] == [
        "aelev_spire.installation",
        "authorize",
    ]
    mounts = [args[i + 1] for i, item in enumerate(args) if item == "--mount"]
    assert len(mounts) == 3
    assert any("target=/run/input,readonly" in m for m in mounts)
    assert not any(
        "_server," in m or "_operator," in m or "bootstrap-output" in m for m in mounts
    )
    assert "--update" not in args and "--privileged" not in args


def test_agent_calls_provider_bootstrap_without_copying_token_to_host(
    transport: dict[str, Any],
) -> None:
    plan = Plan.model_validate(transport["document"]["plan"])
    transport["engine"].volumes[plan.spire.project + "_bootstrap-output"] = (
        provider_volume(plan.spire.project, "bootstrap-output")
    )
    args = invoke(transport, "agent")
    assert args[args.index("--project") + 1] == plan.agent_project("control")
    assert args[args.index("--compose-project") + 1] == plan.agent_compose_project(
        "control"
    )
    assert (
        args[args.index("--container-name") + 1]
        == "aelev_infrastructure_spire_advance_screening_control_agent"
    )
    assert (
        args[args.index("--bootstrap-volume") + 1]
        == plan.spire.project + "_bootstrap-output"
    )
    assert not any("join-token" in part for part in args)
    assert not any("target=/run/input" in part for part in args)


def test_local_svid_check_never_has_docker_socket_or_provider_state(
    transport: dict[str, Any],
) -> None:
    plan = Plan.model_validate(transport["document"]["plan"])
    volume = provider_volume(plan.agent_project("control"), "svid")
    volume["Options"] = {
        "type": "tmpfs",
        "device": "tmpfs",
        "o": "size=2m,uid=10001,gid=10001,mode=0700",
    }
    transport["engine"].volumes[volume["Name"]] = volume
    args = invoke(transport, "verify")
    assert args[args.index("--user") + 1] == "10001:10001"
    assert args.count("--mount") == 1
    assert not any("docker.sock" in v for v in args)
    assert "advance_screening.installation_identity_check" in args
    assert "aelev_spire.installation" not in args


def test_foreign_agent_volume_is_never_initialized_or_started(
    transport: dict[str, Any],
) -> None:
    plan = Plan.model_validate(transport["document"]["plan"])
    volume = provider_volume(plan.agent_project("control"), "installer")
    volume["Labels"]["io.aelev.installation"] = "another-installation"
    transport["engine"].volumes[volume["Name"]] = volume
    transport["engine"].volumes[plan.spire.project + "_bootstrap-output"] = (
        provider_volume(plan.spire.project, "bootstrap-output")
    )
    with pytest.raises(ValueError, match="RESOURCE_UNCONFIRMED"):
        invoke(transport, "agent")
    assert not any(c[0] == "run" for c in transport["engine"].commands)


@pytest.mark.parametrize(
    "diagnostic,code",
    [
        (b'{"code":"SPIRE_OPERATOR_REVOKED"}\n', "ASC_INSTALL_SPIRE_OPERATOR_REVOKED"),
        (
            b"private credentials must not escape\n",
            "ASC_INSTALL_DOCKER_OPERATION_FAILED",
        ),
        (
            b'{"code":"SPIRE_OPERATOR_REVOKED","private":"not-returned"}\n',
            "ASC_INSTALL_DOCKER_OPERATION_FAILED",
        ),
    ],
)
def test_only_closed_provider_error_codes_cross_output_boundary(
    monkeypatch: pytest.MonkeyPatch, diagnostic: bytes, code: str
) -> None:
    def failed(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess([], 1, b"", diagnostic)

    monkeypatch.setattr(module.subprocess, "run", failed)
    with pytest.raises(ValueError, match="^" + code + "$"):
        module.execute(["run", "aelev_spire.installation"], None)


def test_svid_probe_failure_keeps_its_safe_specific_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            [], 1, b"", b'{"code":"ASC_INSTALL_SPIRE_IDENTITY_UNCONFIRMED"}\n'
        )

    monkeypatch.setattr(module.subprocess, "run", failed)
    with pytest.raises(ValueError, match="^ASC_INSTALL_SPIRE_IDENTITY_UNCONFIRMED$"):
        module.execute(["run", "advance_screening.installation_identity_check"], None)
