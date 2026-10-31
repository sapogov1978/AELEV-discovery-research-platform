"""Export only an exact prepared own invitation, never recreate missing keys."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from test_installation_compute_configuration import plan
from test_native_weights import model

from advance_screening import compute_bootstrap
from advance_screening import installation_compute_configuration as configuration
from advance_screening import installation_native as native
from advance_screening.installation_client import reserve_root
from advance_screening.installation_spire import configure, parameters


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    original = native.SERVICE
    service = tmp_path / "service"
    (service / "host-runtime").mkdir(parents=True)
    shutil.copyfile(
        original / "host-runtime/asc_host_artifacts.py",
        service / "host-runtime/asc_host_artifacts.py",
    )
    raw = b"GGUFprivate-invitation-export-software-fixture"
    metadata = model(raw)
    (service / "model-lock.json").write_text(json.dumps({"models": [metadata]}))
    for module in (native, compute_bootstrap):
        monkeypatch.setattr(module, "SERVICE", service)
    monkeypatch.setattr(configuration, "ROOT", service)
    value = plan()
    root = reserve_root(tmp_path / "compute", "compute", value.installation_id)
    configure(parameters(value), root, "compute")
    expected = configuration.native_plan(
        value, {"engine_digest": "b" * 64, "backend_port": 18189}
    )
    native.configure_value(expected, root)
    source = tmp_path / "fixture.gguf"
    source.write_bytes(raw)
    compute_bootstrap.prepare_native(root, source)
    return dict(root=root, expected=expected)


def test_export_is_read_only_repeatable_and_not_a_public_receipt(
    fixture: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    root = fixture["root"]
    before = {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    first = native.invitation(root, fixture["expected"])
    assert native.invitation(root, fixture["expected"]) == first
    assert (
        first["token"]
        and first["installation_id"] == fixture["expected"]["installation_id"]
    )
    assert {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    } == before
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "bad", ["scope", "owner", "token", "missing-key", "weights", "missing-weights"]
)
def test_drift_does_not_regenerate_or_export_unknown_material(
    fixture: dict[str, Any], bad: str
) -> None:
    root = fixture["root"]
    expected = copy.deepcopy(fixture["expected"])
    if bad == "scope":
        expected["engine_digest"] = "f" * 64
    elif bad == "owner":
        path = root / "runtime/native/owner.json"
        value = json.loads(path.read_bytes())
        path.write_text(json.dumps({**value, "installation_id": "other"}))
    elif bad == "token":
        path = root / "native-invitation.json"
        value = json.loads(path.read_bytes())
        path.write_text(json.dumps({**value, "token": "wrong"}))
    elif bad == "missing-key":
        (root / "runtime/native/bridge.key").unlink()
    elif bad == "weights":
        (root / "weights/fixture.gguf").write_bytes(b"GGUFcorrupt")
    else:
        (root / "runtime/native/base-model.json").unlink()
    before = {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    with pytest.raises((ValueError, OSError)):
        native.invitation(root, expected)
    assert {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    } == before
