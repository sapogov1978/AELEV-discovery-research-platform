"""Advance compute station admits only one opaque immutable provider."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def station() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "advance_compute_station", ROOT / "compute-runtime" / "station.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def configuration(image: str, **changes: object) -> dict[str, object]:
    service: dict[str, object] = {
        "image": image,
        "environment": {
            "AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG": (
                "/run/secrets/compute-provider/declared-settings.json"
            )
        },
        "volumes": [
            {
                "target": "/run/secrets/provider/credential.env",
                "read_only": True,
            }
        ],
        "networks": {"provider-egress": None},
        "labels": {
            "io.aelev.owner": "advance-screening",
            "io.aelev.advance-screening.compute-contract": "opaque-provider-v1",
        },
    }
    service.update(changes)
    return {"services": {"advance-screening-compute-provider": service}}


def test_station_requires_exact_image(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    pinned = "registry.example/provider@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "execute",
        Mock(return_value=json.dumps(configuration(pinned))),
    )
    assert set(module.configuration(["docker"])["services"]) == {
        "advance-screening-compute-provider"
    }


def test_named_tls_volume_is_explicit_and_read_only(tmp_path: Path) -> None:
    module = station()
    env = tmp_path / "station.env"
    env.write_text("AELEV_ASC_COMPUTE_TLS_VOLUME=owner_fixture_tls\n")
    command = module.command("/usr/bin/docker", "unix:///run/docker.sock", env)
    assert command[-2:] == ["-f", str(ROOT / "deployment/compose.compute.volume.yml")]
    model = configuration("registry.example/provider@sha256:" + "a" * 64)
    model["volumes"] = {"tls": {"name": "owner_fixture_tls", "external": True}}
    service = model["services"]["advance-screening-compute-provider"]
    service["volumes"].append(
        {
            "type": "volume",
            "source": "tls",
            "target": "/run/secrets/compute-provider",
            "read_only": True,
        }
    )
    module.directory_inputs(model)
    service["volumes"][-1]["read_only"] = False
    with pytest.raises(RuntimeError, match="TLS_DIRECTORY_REQUIRED"):
        module.directory_inputs(model)


@pytest.mark.parametrize(
    "value", ["../foreign", "tls,other", "name\nAELEV_ASC_COMPUTE_TLS_VOLUME=second"]
)
def test_invalid_or_ambiguous_tls_volume_is_refused(tmp_path: Path, value: str) -> None:
    module = station()
    env = tmp_path / "station.env"
    env.write_text("AELEV_ASC_COMPUTE_TLS_VOLUME=" + value + "\n")
    with pytest.raises(RuntimeError, match="TLS_VOLUME_INVALID"):
        module.command("/usr/bin/docker", "unix:///run/docker.sock", env)


@pytest.mark.parametrize("field", ("environment", "command", "entrypoint"))
def test_station_rejects_provider_overrides(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    module = station()
    pinned = "registry.example/provider@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "execute",
        Mock(return_value=json.dumps(configuration(pinned, **{field: ["forbidden"]}))),
    )
    with pytest.raises(RuntimeError, match="PROVIDER_OVERRIDE_FORBIDDEN"):
        module.configuration(["docker"])


def test_compose_has_no_provider_configuration() -> None:
    compose = (ROOT / "deployment" / "compose.compute.yml").read_text()
    for forbidden in ("command:", "entrypoint:", "Qwen", "LoRA"):
        assert forbidden not in compose
    assert "/run/secrets/provider/credential.env" in compose
    assert "provider-egress" in compose
    assert "internal: true" not in compose


def test_station_rejects_missing_provider_secret_or_egress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/provider@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "execute",
        Mock(return_value=json.dumps(configuration(pinned, volumes=[], networks={}))),
    )
    with pytest.raises(RuntimeError, match="PROVIDER_RUNTIME_INVALID"):
        module.configuration(["docker"])


@pytest.mark.parametrize(
    "value",
    [
        "relative.json",
        "/foreign/settings.json",
        "/run/secrets/compute-provider/../settings.json",
    ],
)
def test_lifecycle_setting_is_scoped_to_the_own_tls_directory(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    module = station()
    model = configuration(
        "registry.example/provider@sha256:" + "a" * 64,
        environment={"AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG": value},
    )
    monkeypatch.setattr(module, "execute", Mock(return_value=json.dumps(model)))
    with pytest.raises(RuntimeError, match="PROVIDER_OVERRIDE_FORBIDDEN"):
        module.configuration(["docker"])


def test_stop_does_not_require_lost_tls_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = station()
    env = tmp_path / "compute.env"
    env.write_text("FIXTURE=1\n")
    model = configuration("registry.example/provider@sha256:" + "a" * 64)
    calls: list[list[str]] = []

    def execute(arguments: list[str], *, capture: bool = False) -> str:
        calls.append(arguments)
        return json.dumps(model) if "config" in arguments else ""

    monkeypatch.setattr(module, "docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module, "local_engine", Mock(return_value=({}, "unix:///run/docker.sock"))
    )
    monkeypatch.setattr(module, "execute", execute)
    module.run("stop", env, 10)
    assert calls[-1][-3:] == ["stop", "--timeout", "10"]
    assert all("up" not in call and "inspect" not in call for call in calls)


@pytest.mark.parametrize("action", ["doctor", "prepare", "start"])
def test_local_image_id_requires_explicit_opt_in_and_never_pulls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    module = station()
    image = "sha256:" + "b" * 64
    model = configuration(image)
    calls: list[list[str]] = []
    inspected = {
        "Id": image,
        "Os": "linux",
        "Architecture": "arm64",
        "Config": {
            "Labels": {
                "io.aelev.owner": "advance-screening",
                "io.aelev.advance-screening.compute-contract": "opaque-provider-v1",
            }
        },
    }

    def execute(arguments: list[str], *, capture: bool = False) -> str:
        calls.append(arguments)
        if "config" in arguments:
            return json.dumps(model)
        if "inspect" in arguments:
            return json.dumps([inspected])
        return ""

    env = tmp_path / "compute.env"
    env.write_text("FIXTURE=1\n")
    monkeypatch.setattr(module, "execute", execute)
    monkeypatch.setattr(module, "docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module,
        "local_engine",
        Mock(return_value=({"Architecture": "aarch64"}, "unix:///run/docker.sock")),
    )
    monkeypatch.setattr(module, "directory_inputs", Mock())
    with pytest.raises(RuntimeError, match="PINNED_IMAGE_REQUIRED"):
        module.configuration(["docker"])
    module.run(action, env, 10, allow_local_image_ids=True)
    assert all("pull" not in call for call in calls)
    if action == "start":
        assert calls[-1][calls[-1].index("up") + 1 :][:2] == ["--pull", "never"]
    inspected["Id"] = "sha256:" + "c" * 64
    with pytest.raises(RuntimeError, match="LOCAL_IMAGE_INVALID"):
        module.run(action, env, 10, allow_local_image_ids=True)
