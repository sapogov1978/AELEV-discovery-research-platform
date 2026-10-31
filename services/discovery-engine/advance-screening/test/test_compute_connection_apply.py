"""Connection handover changes placement only, under the existing SQL barrier."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_compute_binding_probe import candidate as candidate_fixture

from advance_screening import installation_compute_connection as connection
from advance_screening.events import digest
from advance_screening.installation_client import reserve_root
from advance_screening.installation_spire import control_descriptor, parameters
from advance_screening.json_codec import encode
from advance_screening.model_runtime import ModelUnavailable

REGISTERED_CANDIDATE = candidate_fixture


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    plan, raw, status, _ = request.getfixturevalue("candidate_fixture")
    root = reserve_root(tmp_path / "client", "control-client", plan.installation_id)
    (root / "qwen").mkdir(mode=0o700)
    old = {
        **control_descriptor(parameters(plan)),
        "url": "https://previous.example.invalid:18190",
    }
    source = encode(old)
    (root / "qwen/connection.json").write_bytes(source)
    selected = Mock(return_value=(raw, digest(raw)))
    check = Mock()
    entered = False

    @contextmanager
    def guard() -> Any:
        nonlocal entered
        assert not entered
        entered = True
        try:
            check()
            yield check
            check()
        finally:
            entered = False

    def proof(*args: Any) -> dict[str, Any]:
        assert entered
        assert args == (plan, root / "qwen", raw, digest(raw))
        return {"runtime_state": status["state"], "model_ready": False}

    probe = Mock(side_effect=proof)
    monkeypatch.setattr(connection, "probe", probe)
    return dict(
        root=root,
        plan=plan,
        raw=raw,
        source=source,
        selected=selected,
        check=check,
        guard=guard,
        probe=probe,
    )


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return connection.apply(
        fixture["plan"],
        fixture["root"],
        daemon_id="isolated-engine",
        release_source=fixture["selected"],
        quiescence=fixture["guard"](),
    )


def test_apply_blocked_model_keeps_release_source_and_completed_repeat(
    fixture: dict[str, Any],
) -> None:
    first = run(fixture)
    root = fixture["root"] / "qwen"
    assert json.loads((root / "connection.json").read_bytes()) == control_descriptor(
        parameters(fixture["plan"])
    )
    assert first["binding_applied"] is True
    assert (
        first["model_ready"]
        is first["queue_resumed"]
        is first["inference_requested"]
        is False
    )
    assert first["release_digest"] == digest(fixture["raw"])
    snapshots = list(root.glob(".connection-updates/*/source-connection.json"))
    assert len(snapshots) == 1 and snapshots[0].read_bytes() == fixture["source"]
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert run(fixture) == first
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    fixture["probe"].assert_called_once()


def test_pause_or_training_block_fails_before_descriptor_write(
    fixture: dict[str, Any],
) -> None:
    fixture["check"].side_effect = ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_ACTIVE")
    with pytest.raises(ValueError, match="QUIESCENCE_ACTIVE"):
        run(fixture)
    assert (fixture["root"] / "qwen/connection.json").read_bytes() == fixture["source"]
    fixture["probe"].assert_not_called()


def test_release_change_during_preflight_never_changes_endpoint(
    fixture: dict[str, Any],
) -> None:
    def changed(*_: Any) -> dict[str, Any]:
        fixture["selected"].return_value = (fixture["raw"], "sha256:" + "0" * 64)
        return {"model_ready": False}

    fixture["probe"].side_effect = changed
    with pytest.raises(ValueError, match="RELEASE_CHANGED"):
        run(fixture)
    assert (fixture["root"] / "qwen/connection.json").read_bytes() == fixture["source"]


def test_failed_tls_never_changes_endpoint(fixture: dict[str, Any]) -> None:
    fixture["probe"].side_effect = ModelUnavailable("ASC_QWEN_CONNECTION_UNAVAILABLE")
    with pytest.raises(ModelUnavailable):
        run(fixture)
    assert (fixture["root"] / "qwen/connection.json").read_bytes() == fixture["source"]


def test_lost_replace_ack_reconciles_without_another_probe_or_write(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = connection.atomic
    lost = False

    def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
        nonlocal lost
        original(path, raw, mode)
        if path.name == "connection.json" and not lost:
            lost = True
            raise OSError("synthetic lost ack")

    monkeypatch.setattr(connection, "atomic", atomic)
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        run(fixture)
    fixture["probe"].side_effect = AssertionError("no second network request")
    result = run(fixture)
    assert result["binding_applied"] is True
    fixture["probe"].assert_called_once()


def test_completed_old_operation_never_reverts_newer_descriptor(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    path = fixture["root"] / "qwen/connection.json"
    later = {
        **json.loads(path.read_bytes()),
        "url": "https://later.example.invalid:18190",
    }
    path.write_bytes(encode(later))
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run(fixture)
    assert json.loads(path.read_bytes()) == later
    fixture["probe"].assert_called_once()
    # Restoring bytes externally cannot clear a durable DRIFT.
    path.write_bytes(encode(control_descriptor(parameters(fixture["plan"]))))
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run(fixture)


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_special_connection_path_fails_closed_without_wait(
    fixture: dict[str, Any], kind: str
) -> None:
    path = fixture["root"] / "qwen/connection.json"
    path.unlink()
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.symlink_to(fixture["root"] / "absent")
    with pytest.raises(ModelUnavailable):
        run(fixture)
    fixture["probe"].assert_not_called()


def test_already_selected_endpoint_still_needs_first_transport_proof(
    fixture: dict[str, Any],
) -> None:
    path = fixture["root"] / "qwen/connection.json"
    path.write_bytes(encode(control_descriptor(parameters(fixture["plan"]))))
    fixture["probe"].side_effect = ModelUnavailable("ASC_QWEN_CONNECTION_UNAVAILABLE")
    with pytest.raises(ModelUnavailable):
        run(fixture)
    assert not list(path.parent.glob(".connection-updates/*/result.json"))


def test_foreign_identity_not_adopted(fixture: dict[str, Any]) -> None:
    path = fixture["root"] / "qwen/connection.json"
    old = json.loads(path.read_bytes())
    old["trust_domain"] = "foreign.example.invalid"
    path.write_bytes(encode(old))
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        run(fixture)
    fixture["probe"].assert_not_called()


def test_explicit_new_operation_can_return_to_previous_endpoint(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    path = fixture["root"] / "qwen/connection.json"
    later = {
        **json.loads(path.read_bytes()),
        "url": "https://later.example.invalid:18190",
    }
    path.write_bytes(encode(later))
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run(fixture)
    operation = str(uuid.uuid4())
    result = connection.apply(
        fixture["plan"],
        fixture["root"],
        daemon_id="isolated-engine",
        release_source=fixture["selected"],
        quiescence=fixture["guard"](),
        operation_id=operation,
    )
    assert result["binding_applied"] is True
    assert path.read_bytes() == encode(control_descriptor(parameters(fixture["plan"])))
    assert (
        len(list(path.parent.glob(".connection-updates/*/source-connection.json"))) == 2
    )
    assert fixture["probe"].call_count == 2


@pytest.mark.parametrize("value", [None, True, [], {}, "wrong", str(uuid.UUID(int=0))])
def test_bad_explicit_operation_is_closed(value: Any) -> None:
    with pytest.raises(ValueError, match="OPERATION_INVALID"):
        connection.validate_operation(value)


def test_same_operation_cannot_change_its_target(fixture: dict[str, Any]) -> None:
    operation = str(uuid.uuid4())
    options: dict[str, Any] = dict(
        daemon_id="isolated-engine",
        release_source=fixture["selected"],
        operation_id=operation,
    )
    connection.apply(
        fixture["plan"], fixture["root"], quiescence=fixture["guard"](), **options
    )
    raw = fixture["plan"].public()
    raw["compute"]["url"] = "https://other.example.invalid:18190"
    plan = connection.Plan.model_validate(raw)
    with pytest.raises(ValueError):
        connection.apply(
            plan, fixture["root"], quiescence=fixture["guard"](), **options
        )
    fixture["probe"].assert_called_once()


@pytest.mark.parametrize(
    "error,code",
    [
        (
            ModelUnavailable("ASC_QWEN_REMOTE_TLS_REJECTED"),
            "ASC_INSTALL_COMPUTE_REMOTE_TLS_REJECTED",
        ),
        (
            ModelUnavailable("ASC_QWEN_SPIRE_IDENTITY_NOT_READY"),
            "ASC_INSTALL_COMPUTE_SPIRE_IDENTITY_NOT_READY",
        ),
        (
            ModelUnavailable("synthetic-private-key-or-response"),
            "ASC_INSTALL_COMPUTE_RUNTIME_UNAVAILABLE",
        ),
        (
            ValueError("ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED"),
            "ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED",
        ),
    ],
)
def test_operator_preserves_only_known_safe_failure_causes(
    error: Exception, code: str
) -> None:
    assert connection.failure_code(error) == code
