"""Portable compute station rejects mutable images and remote Docker contexts."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def station() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "deep_screening_compute_station", ROOT / "compute-runtime" / "station.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def configuration(image: str) -> dict[str, object]:
    return {
        "services": {
            "deep-screening-model-module": {"image": image},
        }
    }


def configured_mode(image: str, mode: str) -> dict[str, object]:
    environment = {"AELEV_DSS_COMPUTE_MODE": mode}
    if mode == "REMOTE_PILOT":
        environment.update(
            {
                **station().REMOTE_CONFIGURATION,
                "AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID": (
                    "spiffe://local.aelev/deep-screening/runtime/test-installation"
                ),
                "AELEV_DSS_REMOTE_PROVIDER_BASE_URL": (
                    "https://workspace-1.ap-southeast-1.maas.aliyuncs.com/"
                    "compatible-mode/v1"
                ),
            }
        )
    return {
        "services": {
            "deep-screening-model-module": {
                "image": image,
                "environment": environment,
                "labels": {"io.aelev.deep-screening.compute-mode": mode},
            },
        }
    }


def test_compute_bundle_is_not_declared_by_control_compose() -> None:
    compute = (ROOT / "compose.compute.yml").read_text()
    assert "extends:" not in compute
    assert "deep-screening-model-module:" in compute


def test_station_requires_one_exact_image(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64

    def pinned_configuration(_arguments: list[str], *, capture: bool = False) -> str:
        return json.dumps(configuration(pinned))

    monkeypatch.setattr(module, "_execute", pinned_configuration)
    assert set(module._configuration(["docker"])["services"]) == {
        "deep-screening-model-module"
    }
    mutable = "registry.example/deep-screening:latest"

    def mutable_configuration(_arguments: list[str], *, capture: bool = False) -> str:
        return json.dumps(configuration(mutable))

    monkeypatch.setattr(module, "_execute", mutable_configuration)
    with pytest.raises(RuntimeError, match="PINNED_IMAGE_REQUIRED"):
        module._configuration(["docker"])


def test_shell_environment_cannot_override_mode_from_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64

    def overridden_configuration(
        _arguments: list[str], *, capture: bool = False
    ) -> str:
        return json.dumps(configured_mode(pinned, "REMOTE_PILOT"))

    monkeypatch.setattr(module, "_execute", overridden_configuration)
    with pytest.raises(RuntimeError, match="ENVIRONMENT_OVERRIDE_FORBIDDEN"):
        module._configuration(["docker"], "LOCAL_RELEASE")


def test_remote_pilot_revision_and_reasoning_are_fixed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    value = configured_mode(pinned, "REMOTE_PILOT")
    service = value["services"]["deep-screening-model-module"]  # type: ignore[index]
    service["environment"]["AELEV_DSS_REMOTE_PROVIDER_MODEL_ID"] = (  # type: ignore[index]
        "qwen3.8-max"
    )

    def mutable_model(_arguments: list[str], *, capture: bool = False) -> str:
        return json.dumps(value)

    monkeypatch.setattr(module, "_execute", mutable_model)
    with pytest.raises(RuntimeError, match="REMOTE_PILOT_CONFIGURATION_INVALID"):
        module._configuration(["docker"], "REMOTE_PILOT")


def test_remote_pilot_rejects_non_provider_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    value = configured_mode(pinned, "REMOTE_PILOT")
    service = value["services"]["deep-screening-model-module"]  # type: ignore[index]
    service["environment"]["AELEV_DSS_REMOTE_PROVIDER_BASE_URL"] = (  # type: ignore[index]
        "https://provider.example/compatible-mode/v1"
    )

    def redirected_provider(_arguments: list[str], *, capture: bool = False) -> str:
        return json.dumps(value)

    monkeypatch.setattr(module, "_execute", redirected_provider)
    with pytest.raises(RuntimeError, match="REMOTE_PILOT_CONFIGURATION_INVALID"):
        module._configuration(["docker"], "REMOTE_PILOT")


def test_remote_pilot_requires_exact_client_spiffe_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    value = configured_mode(pinned, "REMOTE_PILOT")
    service = value["services"]["deep-screening-model-module"]  # type: ignore[index]
    service["environment"]["AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID"] = (  # type: ignore[index]
        "https://not-a-spiffe-identity.example/runtime"
    )

    def invalid_identity(_arguments: list[str], *, capture: bool = False) -> str:
        return json.dumps(value)

    monkeypatch.setattr(module, "_execute", invalid_identity)
    with pytest.raises(RuntimeError, match="REMOTE_PILOT_CONFIGURATION_INVALID"):
        module._configuration(["docker"], "REMOTE_PILOT")


def test_station_rejects_remote_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    answers = iter(
        (
            "remote",
            json.dumps([{"Endpoints": {"docker": {"Host": "ssh://compute.example"}}}]),
        )
    )

    def execute(_arguments: list[str], *, capture: bool = False) -> str:
        return next(answers)

    monkeypatch.setattr(module, "_execute", execute)
    with pytest.raises(RuntimeError, match="REMOTE_DOCKER_FORBIDDEN"):
        module._local_engine("/usr/bin/docker")


def test_compose_is_pinned_to_the_verified_local_endpoint(tmp_path: Path) -> None:
    module = station()
    env_file = tmp_path / "compute.env"
    env_file.write_text("AELEV_DSS_COMPUTE_MODE=LOCAL_RELEASE\n")
    command = module._compose("/usr/bin/docker", "unix:///run/docker.sock", env_file)
    assert command[:4] == [
        "/usr/bin/docker",
        "--host",
        "unix:///run/docker.sock",
        "compose",
    ]
    assert str(ROOT / "compose.compute.remote-pilot.yml") not in command


def test_remote_pilot_uses_only_the_explicit_overlay(tmp_path: Path) -> None:
    module = station()
    env_file = tmp_path / "compute.env"
    env_file.write_text("AELEV_DSS_COMPUTE_MODE=REMOTE_PILOT\n")
    command = module._compose("/usr/bin/docker", "unix:///run/docker.sock", env_file)
    assert command[-2:] == [
        "-f",
        str(ROOT / "compose.compute.remote-pilot.yml"),
    ]


def test_compute_mode_is_closed_and_required(tmp_path: Path) -> None:
    module = station()
    env_file = tmp_path / "compute.env"
    env_file.write_text("AELEV_DSS_COMPUTE_MODE=AUTO\n")
    with pytest.raises(RuntimeError, match="COMPUTE_MODE_INVALID"):
        module._compose("/usr/bin/docker", "unix:///run/docker.sock", env_file)
    env_file.write_text("OWNER=deep-screening\n")
    with pytest.raises(RuntimeError, match="COMPUTE_MODE_INVALID"):
        module._compose("/usr/bin/docker", "unix:///run/docker.sock", env_file)


def test_unix_and_windows_entries_expose_same_lifecycle() -> None:
    unix = (ROOT / "compute-runtime" / "bootstrap.sh").read_text()
    windows = (ROOT / "compute-runtime" / "bootstrap.ps1").read_text()
    source = (ROOT / "compute-runtime" / "station.py").read_text()
    for action in ("doctor", "prepare", "start", "status", "stop"):
        assert action in source
    assert "station.py" in unix
    assert "station.py" in windows
