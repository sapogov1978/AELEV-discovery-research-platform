"""One coordinated install prepares once and resumes the same native generation."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_native_connection_generation import fixture as connection_fixture
from test_native_installation_state import installation

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_native_preparation as preparation  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

_REGISTERED = (connection_fixture, installation)
IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def fixture(
    connection_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data = connection_fixture
    root = data["root"]
    source = json.loads(preparation.configuration.current(root))
    source.update(threads=2, memory_gib=8, client_directory=str(root / "clients"))
    artifacts.save(root / "config.json", source)
    data["source"] = preparation.configuration.current(root)
    data["invitation"]["backend_port"] = source["port"]
    data["candidate"].update(
        port=source["port"],
        threads=2,
        memory_gib=8,
        client_directory=str(root / "clients"),
    )
    data["raw"] = preparation.configuration.encoded(data["invitation"])
    data["document"] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "restore_image": IMAGE,
        "plan": {
            "installation_id": data["invitation"]["installation_id"],
            "control": {"project": "asc-control-proof"},
            "compute": {"backend": "metal"},
        },
    }
    client = Mock(
        spec=RecoveryOperator, project="asc-control-proof", daemon="fixture-daemon"
    )
    client.command.return_value = b"fixture-daemon\n"
    data["client"] = client
    data["lost_ack"] = False

    def install(args: Any, *, compute_scope: tuple[str, str, str]) -> None:
        assert args.root == root and args.backend == "metal"
        assert (
            args.port == source["port"] and args.threads == 2 and args.memory_gib == 8
        )
        assert args.model_directory == Path(source["model"]).parent
        assert args.client_directory == root / "clients"
        assert args.prepare_only is args.no_start is True and args.invitation is None
        assert compute_scope == (
            client.daemon,
            IMAGE,
            preparation.configuration.sha(
                preparation.configuration.encoded(data["document"])
            ),
        )
        assert (
            json.loads(artifacts.read_private(args.compute_request)) == data["document"]
        )
        # The actual install lease is held, not merely a mocked flag.
        with pytest.raises(BlockingIOError), artifacts.instance_lock(
            root, "install.lock"
        ):
            pytest.fail("native install lease was not held")
        preparation.configuration.prepare(
            root,
            data["candidate"],
            source=data["source"],
            verify_package=preparation.installer.verify_bundle,
            native=data["raw"],
        )
        if data["lost_ack"]:
            raise ValueError("ASC_INSTALL_PREPARED_ACK_LOST")

    installed = Mock(side_effect=install)
    monkeypatch.setattr(preparation.installer, "install", installed)
    data["installed"] = installed
    return data


def ensure(data: dict[str, Any]) -> None:
    preparation.ensure(
        data["root"],
        data["document"],
        client=data["client"],
        installation=data["invitation"]["installation_id"],
        installer_image=IMAGE,
    )


def test_first_preparation_and_repeat_keep_one_unapplied_generation(
    fixture: dict[str, Any],
) -> None:
    ensure(fixture)
    selected = preparation.configuration.selected(fixture["root"])
    assert (
        selected is not None and preparation.configuration.phase(selected) == "PREPARED"
    )
    first = {
        str(p.relative_to(selected)): p.read_bytes()
        for p in selected.rglob("*")
        if p.is_file()
    }
    ensure(fixture)
    fixture["installed"].assert_called_once()
    assert preparation.configuration.current(fixture["root"]) == fixture["source"]
    assert preparation.configuration.read_native(fixture["root"]) is None
    assert not (fixture["root"] / "connection.json").exists()
    assert {
        str(p.relative_to(selected)): p.read_bytes()
        for p in selected.rglob("*")
        if p.is_file()
    } == first


def test_lost_prepare_ack_reconciles_without_rebuilding_or_refetching_identity(
    fixture: dict[str, Any],
) -> None:
    fixture["lost_ack"] = True
    with pytest.raises(ValueError, match="ACK_LOST"):
        ensure(fixture)
    ensure(fixture)
    fixture["installed"].assert_called_once()
    assert preparation.configuration.current(fixture["root"]) == fixture["source"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("port", True),
        ("port", 80),
        ("threads", 0),
        ("threads", 65),
        ("memory_gib", 5),
        ("memory_gib", 65),
    ],
)
def test_invalid_legacy_resources_are_not_replaced_by_defaults(
    fixture: dict[str, Any], field: str, value: Any
) -> None:
    old = json.loads(fixture["source"])
    artifacts.save(fixture["root"] / "config.json", {**old, field: value})
    with pytest.raises(ValueError, match="RESOURCE_BINDING_INVALID"):
        ensure(fixture)
    fixture["installed"].assert_not_called()
    assert not (fixture["root"] / "deployment-inputs").exists()


@pytest.mark.parametrize(
    "field",
    ["owner", "host", "selection", "native_compute", "model", "client_directory"],
)
def test_foreign_or_missing_source_cannot_trigger_new_preparation(
    fixture: dict[str, Any], field: str
) -> None:
    old = json.loads(fixture["source"])
    old[field] = (
        True
        if field == "native_compute"
        else ({} if field in {"host", "selection"} else "foreign")
    )
    artifacts.save(fixture["root"] / "config.json", old)
    with pytest.raises(ValueError, match="EXISTING_RELEASE_INVALID"):
        ensure(fixture)
    fixture["installed"].assert_not_called()


def test_prepared_drift_never_falls_back_to_another_install(
    fixture: dict[str, Any],
) -> None:
    ensure(fixture)
    selected = preparation.configuration.selected(fixture["root"])
    assert selected is not None
    artifacts.save(selected / "native-invitation.json", {"foreign": True})
    with pytest.raises(ValueError):
        ensure(fixture)
    fixture["installed"].assert_called_once()


def test_changed_daemon_fails_before_request_or_child(fixture: dict[str, Any]) -> None:
    fixture["client"].command.return_value = b"foreign-daemon"
    with pytest.raises(ValueError, match="CONTROL_DAEMON_CHANGED"):
        ensure(fixture)
    fixture["installed"].assert_not_called()
    assert not (fixture["root"] / "deployment-inputs").exists()


def test_changed_immutable_request_is_preserved(fixture: dict[str, Any]) -> None:
    inputs = artifacts.owner_root(fixture["root"] / "deployment-inputs")
    path = inputs / (
        preparation.configuration.sha(
            preparation.configuration.encoded(fixture["document"])
        )
        + ".json"
    )
    artifacts.save(path, {"foreign": True})
    before = path.read_bytes()
    with pytest.raises(ValueError, match="PREPARATION_REQUEST_CHANGED"):
        ensure(fixture)
    assert path.read_bytes() == before
    fixture["installed"].assert_not_called()


def test_scope_is_checked_before_any_source_or_docker_operation(
    fixture: dict[str, Any],
) -> None:
    fixture["document"] = copy.deepcopy(fixture["document"])
    fixture["document"]["plan"]["control"]["project"] = "foreign"
    with pytest.raises(ValueError, match="PREPARATION_SCOPE_INVALID"):
        ensure(fixture)
    fixture["installed"].assert_not_called()
    fixture["client"].command.assert_not_called()
