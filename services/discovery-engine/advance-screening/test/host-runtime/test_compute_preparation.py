"""Native preparation captures its own invitation without a human secret file."""

from __future__ import annotations

import hashlib
import json
import platform
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_compute as compute  # noqa: E402

IMAGE = "sha256:" + "a" * 64
PROJECT = "asc-compute-proof"


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    installation = str(uuid4())
    config = {
        "host": {"system": "Darwin"},
        "selection": {"backend": "metal"},
        "binary_digest": "b" * 64,
        "model_digest": "c" * 64,
        "port": 18189,
        "docker_context": "desktop-linux",
    }
    native = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "node_id": str(uuid4()),
        "model_digest": config["model_digest"],
        "engine_digest": config["binary_digest"],
        "backend_port": config["port"],
        "backend": "metal",
        "host_system": "Darwin",
        "training_profile": None,
    }
    invitation = {**native, "bridge_port": 18192, "token": secrets.token_urlsafe(48)}
    report = {
        "code": "ASC_INSTALL_COMPUTE_RUNTIME_STARTED_NATIVE_BINDING_REQUIRED",
        "compute_project": PROJECT,
        "state_volume": PROJECT + "_compute-state",
        "native_plan": native,
        "images": {"compute": IMAGE},
        "runtime_started": True,
        "weights_prepared": True,
        "model_ready": False,
        "installation_ready": False,
        "queue_resumed": False,
    }
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    commands: list[tuple[list[str], bytes | None]] = []
    labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": installation,
        "io.aelev.project": PROJECT,
        "io.aelev.role": "compute-state",
    }
    image = {
        "Id": IMAGE,
        "Config": {
            "Labels": {
                "io.aelev.asc.compute-bootstrap": "1",
                "io.aelev.asc.recovery-handoff": "1",
            }
        },
    }

    def command(*args: str) -> bytes:
        commands.append((list(args), None))
        if args[0] == "info":
            return b"daemon"
        if args[0] == "volume":
            return json.dumps(
                {"Labels": labels, "Driver": "local", "Scope": "local", "Options": None}
            ).encode()
        if args[0] == "image":
            return json.dumps(image).encode()
        raise AssertionError(args)

    def runner(
        args: Sequence[str], payload: bytes | None, timeout: float | None
    ) -> bytes:
        assert timeout is None
        commands.append((list(args), payload))
        assert payload is not None and json.loads(payload) == native
        return json.dumps(invitation).encode()

    client = Mock()
    client.docker = "/fixture/docker"
    client.endpoint = "unix:///fixture/docker.sock"
    client.daemon = "daemon"
    client.command.side_effect = command
    client.runner.side_effect = runner
    return dict(
        root=tmp_path,
        config=config,
        native=native,
        invitation=invitation,
        report=report,
        installation=installation,
        client=client,
        commands=commands,
        labels=labels,
        image=image,
    )


def export(value: dict[str, Any]) -> bytes:
    return compute.export(
        value["client"],
        value["installation"],
        value["config"],
        value["root"],
        value["report"],
    )


def test_private_export_is_read_only_exact_and_not_in_env_or_files(
    fixture: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert json.loads(export(fixture)) == fixture["invitation"]
    argv = next(args for args, _payload in fixture["commands"] if "run" in args)
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--log-driver") + 1] == "none"
    assert argv[argv.index("--user") + 1] == "10001:10001"
    assert argv[argv.index("--mount") + 1] == (
        "type=volume,source="
        + PROJECT
        + "_compute-state,target=/var/lib/aelev-compute,readonly"
    )
    assert "--read-only" in argv and "--rm" in argv
    assert not any("docker.sock" in a for a in argv[4:])
    assert fixture["invitation"]["token"] not in " ".join(argv)
    assert not list(fixture["root"].iterdir())
    assert capsys.readouterr().out == capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "bad", ["model", "engine", "port", "installation", "volume", "owner", "image"]
)
def test_foreign_or_changed_private_scope_is_never_exported(
    fixture: dict[str, Any], bad: str
) -> None:
    if bad in {"model", "engine", "port", "installation"}:
        key = {
            "model": "model_digest",
            "engine": "engine_digest",
            "port": "backend_port",
            "installation": "installation_id",
        }[bad]
        fixture["report"]["native_plan"][key] = "foreign"
    elif bad == "volume":
        fixture["report"]["state_volume"] = "foreign"
    elif bad == "owner":
        fixture["labels"]["io.aelev.installation"] = "foreign"
    else:
        fixture["image"]["Config"]["Labels"]["io.aelev.asc.compute-bootstrap"] = "0"
    with pytest.raises(ValueError):
        export(fixture)
    fixture["client"].runner.assert_not_called()


@pytest.mark.parametrize(
    "scope",
    ["standalone", "bound", "daemon-changed", "installer-changed", "request-changed"],
)
@pytest.mark.parametrize("with_recovery", [False, True])
def test_same_invocation_prepares_compute_then_passes_private_bytes(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    with_recovery: bool,
) -> None:
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "restore_image": IMAGE,
        "plan": {
            "installation_id": fixture["installation"],
            "environment": "local",
            "control": {"project": "asc-control-proof"},
            "compute": {"project": PROJECT, "backend": "metal"},
            "images": {"installer": IMAGE},
        },
    }
    if with_recovery:
        document["recovery_image"] = "aelev/recovery:approved@sha256:" + "f" * 64
    path = fixture["root"] / "deployment-request.json"
    artifacts.save(path, document)
    monkeypatch.setattr(compute.shutil, "which", lambda _name: "/fixture/docker")
    output = Mock(
        side_effect=[
            json.dumps(
                [{"Endpoints": {"docker": {"Host": "unix:///fixture/docker.sock"}}}]
            ),
            json.dumps({"OSType": "linux", "ID": "daemon"}),
        ]
    )
    monkeypatch.setattr(compute.hardware, "output", output)
    monkeypatch.setattr(
        compute, "RecoveryOperator", Mock(return_value=fixture["client"])
    )
    actor = Mock()
    actor.stage.return_value = fixture["report"]
    monkeypatch.setattr(compute, "ControlRecovery", Mock(return_value=actor))
    expected = (
        None
        if scope == "standalone"
        else (
            "foreign-daemon" if scope == "daemon-changed" else "daemon",
            "sha256:" + "f" * 64 if scope == "installer-changed" else IMAGE,
            (
                "f" * 64
                if scope == "request-changed"
                else hashlib.sha256(path.read_bytes()).hexdigest()
            ),
        )
    )
    if scope.endswith("changed"):
        with pytest.raises(
            ValueError, match="DAEMON_CHANGED|OPERATOR_CHANGED|REQUEST_CHANGED"
        ):
            compute.prepare(
                fixture["root"], fixture["config"], path, expected_scope=expected
            )
        actor.ensure_operator.assert_not_called()
        actor.stage.assert_not_called()
        fixture["client"].runner.assert_not_called()
        return
    assert (
        json.loads(
            compute.prepare(
                fixture["root"], fixture["config"], path, expected_scope=expected
            )
        )
        == fixture["invitation"]
    )
    request = actor.stage.call_args.args[0]
    assert (
        request["action"] == "compute-prepare" and request["plan"] == document["plan"]
    )
    assert request["release"] == {"engine_digest": "b" * 64, "backend_port": 18189}
    actor.ensure_operator.assert_called_once()
    assert not (fixture["root"] / "native-invitation.json").exists()


@pytest.mark.parametrize(
    "endpoint", ["tcp://foreign:2375", "ssh://foreign", "unix:///bad\npath"]
)
def test_context_cannot_contact_remote_daemon_before_scope_check(
    fixture: dict[str, Any], endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "restore_image": IMAGE,
        "plan": {
            "installation_id": fixture["installation"],
            "compute": {"backend": "metal"},
        },
    }
    path = fixture["root"] / "request.json"
    artifacts.save(path, document)
    monkeypatch.setattr(compute.shutil, "which", lambda _name: "/fixture/docker")
    output = Mock(
        return_value=json.dumps([{"Endpoints": {"docker": {"Host": endpoint}}}])
    )
    monkeypatch.setattr(compute.hardware, "output", output)
    with pytest.raises(ValueError, match="DOCKER_REQUIRED"):
        compute.prepare(fixture["root"], fixture["config"], path)
    assert output.call_count == 1


def test_stale_installer_without_coordinator_is_not_accepted(
    fixture: dict[str, Any],
) -> None:
    fixture["image"]["Config"]["Labels"].pop("io.aelev.asc.recovery-handoff")
    with pytest.raises(ValueError, match="OPERATOR_PROTOCOL_MISMATCH"):
        compute.selected_image(fixture["client"], IMAGE)
    assert not any(args[0] == "pull" for args, _payload in fixture["commands"])


def test_mutable_compute_installer_is_rejected_in_every_environment(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="PINNED_IMAGE_REQUIRED"):
        compute.selected_image(fixture["client"], "aelev/installer:mutable")
    assert fixture["commands"] == []
