"""The native connection belongs to the same durable installation generation."""

from __future__ import annotations

import base64
import json
import platform
import secrets
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_native_installation_state import apply, installation

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_installation_state as state  # noqa: E402
import asc_host_services as services  # noqa: E402

_REGISTERED = installation


@pytest.fixture
def fixture(
    installation: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    root, candidate = installation
    bundle = Path(candidate["bundle"])
    module = bundle / "asc_host_native_bridge.py"
    module.write_bytes(b"# fixture native module\n")
    artifacts.save(
        bundle / "package.json",
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "files": {module.name: artifacts.digest(module)},
        },
    )
    digest = artifacts.digest(bundle / "package.json")
    renamed = bundle.parent / digest
    bundle.rename(renamed)
    candidate = {**candidate, "bundle": str(renamed), "native_compute": True}
    invitation = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": str(uuid4()),
        "node_id": str(uuid4()),
        "model_digest": candidate["model_digest"],
        "engine_digest": candidate["binary_digest"],
        "backend_port": candidate["port"],
        "backend": "metal",
        "host_system": "Darwin",
        "bridge_port": 18192,
        "token": secrets.token_urlsafe(48),
        "training_profile": None,
    }
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    raw = state.encoded(invitation)
    return dict(root=root, candidate=candidate, invitation=invitation, raw=raw)


def prepare(data: dict[str, Any]) -> Path:
    return state.prepare(
        data["root"],
        data["candidate"],
        source=state.current(data["root"]),
        verify_package=installer.verify_bundle,
        native=data["raw"],
    )


def test_preparation_keeps_connection_private_offline_and_unapplied(
    fixture: dict[str, Any],
) -> None:
    root = fixture["root"]
    before = state.current(root)
    operation = prepare(fixture)
    assert state.current(root) == before and state.read_native(root) is None
    record, source, target = state.load(operation, root)
    assert source == before and json.loads(target)["native_compute"] is True
    assert base64.b64decode(record["native"]["target"]) == fixture["raw"]
    assert (operation / "native-invitation.json").read_bytes() == fixture["raw"]
    assert prepare(fixture) == operation
    assert (operation / "native-invitation.json").stat().st_mode & 0o777 == 0o600


def test_apply_and_repeat_preserve_original_configuration_and_connection(
    fixture: dict[str, Any],
) -> None:
    root = fixture["root"]
    before = state.current(root)
    operation = prepare(fixture)
    exports = Mock()
    result = apply(root, operation, exports=exports)
    assert result == fixture["candidate"] and state.read_native(root) == fixture["raw"]
    assert (root / "previous-config.json").read_bytes() == before
    assert apply(root, operation, exports=exports) == result
    assert prepare(fixture) == operation
    exports.assert_called_once_with(result)


@pytest.mark.parametrize(
    "phase", ["connection-before", "connection-after", "config-after", "export"]
)
def test_interruption_keeps_same_generation_and_exact_old_state(
    fixture: dict[str, Any],
    phase: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = fixture["root"]
    before = state.current(root)
    operation = prepare(fixture)
    replace = state.replace

    def interrupted(path: Path, old: bytes | None, new: bytes) -> None:
        if phase == "connection-before" and path.name == "native-compute.json":
            raise RuntimeError("INTERRUPTED")
        replace(path, old, new)
        if (
            phase == "connection-after"
            and path.name == "native-compute.json"
            or phase == "config-after"
            and path.name == "config.json"
        ):
            raise RuntimeError("INTERRUPTED")

    monkeypatch.setattr(state, "replace", interrupted)
    exports = (
        Mock(side_effect=RuntimeError("INTERRUPTED")) if phase == "export" else Mock()
    )
    with pytest.raises(RuntimeError, match="INTERRUPTED"):
        apply(root, operation, exports=exports)
    assert state.selected(root) == operation
    assert state.phase(operation) != "EXPORTED"
    with pytest.raises(ValueError, match="CONFIGURATION_NOT_APPLIED"):
        services.start(fixture["candidate"], root)
    monkeypatch.setattr(state, "replace", replace)
    apply(root, operation)
    assert state.read_native(root) == fixture["raw"]
    assert (root / "previous-config.json").read_bytes() == before
    assert state.phase(operation) == "EXPORTED"


@pytest.mark.parametrize("guard", ["stopped", "idle", "runtime"])
def test_failed_quiescence_never_writes_connection(
    fixture: dict[str, Any], guard: str
) -> None:
    root = fixture["root"]
    operation = prepare(fixture)
    if guard == "runtime":
        with artifacts.instance_lock(root, "runtime.lock"), pytest.raises(
            ValueError, match="QUIESCENCE"
        ):
            apply(root, operation)
    else:
        with pytest.raises(ValueError, match="QUIESCENCE"):
            apply(
                root, operation, **{guard: Mock(side_effect=ValueError("QUIESCENCE"))}
            )
    assert state.read_native(root) is None and state.phase(operation) == "PREPARED"


@pytest.mark.parametrize(
    "field,value",
    [
        ("node_id", "invalid"),
        ("model_digest", "a" * 64),
        ("engine_digest", "b" * 64),
        ("backend_port", 65536),
        ("backend", "cpu"),
        ("host_system", "Linux"),
        ("bridge_port", True),
        ("token", "invalid"),
        ("training_profile", "unknown"),
    ],
)
def test_invalid_invitation_does_not_prepare_or_touch_connection(
    fixture: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    fixture["raw"] = state.encoded({**fixture["invitation"], field: value})
    with pytest.raises(ValueError):
        prepare(fixture)
    assert (
        state.selected(fixture["root"]) is None
        and state.read_native(fixture["root"]) is None
    )


def test_known_connection_is_never_rotated_implicitly(fixture: dict[str, Any]) -> None:
    root = fixture["root"]
    previous = {**fixture["invitation"], "node_id": str(uuid4())}
    artifacts.save(root / "native-compute.json", previous)
    before = state.read_native(root)
    with pytest.raises(ValueError, match="EXISTING_SCOPE_CHANGED"):
        prepare(fixture)
    assert state.read_native(root) == before and state.selected(root) is None


@pytest.mark.parametrize(
    "phase", ["PREPARED", "CONNECTION_INTENT", "CONFIGURED", "EXPORTED"]
)
def test_changed_connection_fails_closed_in_every_phase(
    fixture: dict[str, Any], phase: str
) -> None:
    root = fixture["root"]
    operation = prepare(fixture)
    if phase in {"CONFIGURED", "EXPORTED"}:
        apply(root, operation)
    state.advance(operation, phase)
    changed = {**fixture["invitation"], "node_id": str(uuid4())}
    artifacts.save(root / "native-compute.json", changed)
    before = state.read_native(root)
    with pytest.raises(ValueError, match="EXISTING_SCOPE_CHANGED"):
        apply(root, operation)
    assert state.read_native(root) == before
