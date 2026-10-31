"""Validate image/hardware binding without loading weights or emulating CUDA."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402

from advance_screening import compute_bootstrap as bootstrap  # noqa: E402
from advance_screening.installation_files import atomic  # noqa: E402

GPU = "GPU-12345678-1234-1234-1234-123456789abc"
OTHER = "GPU-ffffffff-ffff-ffff-ffff-ffffffffffff"


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = artifacts.owner_root(tmp_path / "compute")
    service = tmp_path / "service"
    service.mkdir()
    model = {"file": "fixture.gguf", "sha256": "a" * 64}
    atomic(
        root / "installation.json",
        json.dumps(
            {"owner": "advance-screening", "installation_id": "fixture"}
        ).encode(),
    )
    atomic(
        service / "model-lock.json",
        json.dumps({"llama_cpp_revision": "fixed", "models": [model]}).encode(),
    )
    build = {
        "owner": "advance-screening",
        "engine_revision": "fixed",
        "engine_digest": "b" * 64,
        "backend": "cuda",
    }
    atomic(service / "compute-build.json", json.dumps(build).encode())
    monkeypatch.setattr(bootstrap, "SERVICE", service)
    fetch = Mock(return_value=root / "weights/fixture.gguf")
    monkeypatch.setattr(bootstrap, "download_model", fetch)
    own = Mock(wraps=artifacts)
    own.digest.return_value = "b" * 64
    hardware = Mock()
    hardware.output.return_value = GPU + ", 8192"
    return dict(
        root=root,
        service=service,
        artifact=own,
        hardware=hardware,
        fetch=fetch,
        build=build,
    )


def selection(*, backend: str = "cuda", training: bool = False) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "backend": backend,
        "devices": [GPU] if backend == "cuda" else [],
        "training": training,
    }


def configure(
    value: dict[str, Any], selected: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    return bootstrap.configure_owned(
        value["root"],
        Path(__file__).resolve().parents[1] / "host-runtime",
        value["artifact"],
        value["hardware"],
        selected,
    )


def test_only_the_approved_gpu_is_visible_and_selected(fixture: dict[str, Any]) -> None:
    runtime, _ = configure(fixture, selection())
    config = json.loads((runtime / "config.json").read_bytes())
    assert config["selection"] == {"backend": "cuda", "devices": [GPU]}
    assert config["training_enabled"] is False
    assert (
        json.loads((fixture["root"] / "compute-selection.json").read_bytes())
        == selection()
    )
    assert configure(fixture, selection())[0] == runtime


def test_unavailable_approved_gpu_never_falls_back_or_downloads(
    fixture: dict[str, Any],
) -> None:
    fixture["hardware"].output.return_value = OTHER + ", 16384"
    with pytest.raises(ValueError, match="CUDA_ISOLATION_UNVERIFIED"):
        configure(fixture, selection())
    fixture["fetch"].assert_not_called()


def test_broader_visibility_is_not_silently_accepted(fixture: dict[str, Any]) -> None:
    fixture["hardware"].output.return_value = OTHER + ", 16384\n" + GPU + ", 8192"
    with pytest.raises(ValueError, match="CUDA_ISOLATION_UNVERIFIED"):
        configure(fixture, selection())
    fixture["fetch"].assert_not_called()


def test_approved_gpu_with_insufficient_vram_is_not_replaced(
    fixture: dict[str, Any],
) -> None:
    fixture["hardware"].output.return_value = GPU + ", 4096"
    with pytest.raises(ValueError, match="SELECTED_CUDA_DEVICE_UNAVAILABLE"):
        configure(fixture, selection())
    fixture["fetch"].assert_not_called()


def test_wrong_image_backend_fails_before_weights(fixture: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="IMAGE_BACKEND_MISMATCH"):
        configure(fixture, selection(backend="cpu"))
    fixture["fetch"].assert_not_called()


def test_missing_training_package_cannot_advertise_a_trainer(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="REMOTE_EXECUTOR_NOT_CONFIGURED"):
        configure(fixture, selection(training=True))
    fixture["fetch"].assert_not_called()


def test_changed_selection_preserves_previous_state(fixture: dict[str, Any]) -> None:
    runtime, _ = configure(fixture, selection())
    before = (runtime / "config.json").read_bytes()
    changed = {**selection(), "devices": [OTHER]}
    with pytest.raises(ValueError, match="EXISTING_SELECTION_PRESERVED"):
        configure(fixture, changed)
    assert (runtime / "config.json").read_bytes() == before
