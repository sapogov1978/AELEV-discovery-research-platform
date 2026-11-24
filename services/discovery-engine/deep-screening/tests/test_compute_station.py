"""Portable compute station admits one immutable opaque provider image."""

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
        "deep_screening_compute_station", ROOT / "compute-runtime" / "station.py"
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
                "/run/secrets/model-module/declared-settings.json"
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
            "io.aelev.owner": "deep-screening",
            "io.aelev.deep-screening.compute-contract": "opaque-provider-v1",
        },
    }
    service.update(changes)
    return {"services": {"deep-screening-model-module": service}}


def test_compute_bundle_is_not_declared_by_control_compose() -> None:
    compute = (ROOT / "compose.compute.yml").read_text()
    assert "extends:" not in compute
    assert "deep-screening-model-module:" in compute
    assert "AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG:" in compute
    assert "command:" not in compute
    assert "entrypoint:" not in compute
    assert "/run/secrets/provider/credential.env" in compute
    assert "provider-egress" in compute
    assert "internal: true" not in compute


def test_station_requires_one_exact_image(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(return_value=json.dumps(configuration(pinned))),
    )
    assert set(module._configuration(["docker"])["services"]) == {
        "deep-screening-model-module"
    }
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(
            return_value=json.dumps(
                configuration("registry.example/deep-screening:latest")
            )
        ),
    )
    with pytest.raises(RuntimeError, match="PINNED_IMAGE_REQUIRED"):
        module._configuration(["docker"])


@pytest.mark.parametrize("field", ("environment", "command", "entrypoint"))
def test_provider_configuration_cannot_be_injected(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(
            return_value=json.dumps(
                configuration(pinned, **{field: {"MODEL": "hidden"}})
            )
        ),
    )
    with pytest.raises(RuntimeError, match="PROVIDER_OVERRIDE_FORBIDDEN"):
        module._configuration(["docker"])


def test_contract_label_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(
            return_value=json.dumps(
                configuration(
                    pinned,
                    labels={
                        "io.aelev.owner": "deep-screening",
                        "io.aelev.deep-screening.compute-contract": "provider-v2",
                    },
                )
            )
        ),
    )
    with pytest.raises(RuntimeError, match="CONTRACT_LABEL_INVALID"):
        module._configuration(["docker"])


def test_provider_secret_and_egress_are_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = station()
    pinned = "registry.example/deep-screening@sha256:" + "a" * 64
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(return_value=json.dumps(configuration(pinned, volumes=[], networks={}))),
    )
    with pytest.raises(RuntimeError, match="PROVIDER_RUNTIME_INVALID"):
        module._configuration(["docker"])


def test_station_rejects_remote_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    module = station()
    answers = iter(
        (
            "remote",
            json.dumps([{"Endpoints": {"docker": {"Host": "ssh://compute.example"}}}]),
        )
    )
    monkeypatch.setattr(module, "_execute", Mock(side_effect=answers))
    with pytest.raises(RuntimeError, match="REMOTE_DOCKER_FORBIDDEN"):
        module._local_engine("/usr/bin/docker")


def test_compose_is_pinned_to_verified_local_endpoint(tmp_path: Path) -> None:
    module = station()
    env_file = tmp_path / "compute.env"
    env_file.write_text("AELEV_DSS_MODEL_MODULE_PROJECT=test\n")
    command = module._compose("/usr/bin/docker", "unix:///run/docker.sock", env_file)
    assert command[:4] == [
        "/usr/bin/docker",
        "--host",
        "unix:///run/docker.sock",
        "compose",
    ]
    assert command[-2:] == ["-f", str(ROOT / "compose.compute.yml")]


def test_environment_file_must_be_regular_and_bounded(tmp_path: Path) -> None:
    module = station()
    missing = tmp_path / "missing.env"
    with pytest.raises(RuntimeError, match="ENV_FILE_INVALID"):
        module._compose("/usr/bin/docker", "unix:///run/docker.sock", missing)


def test_named_tls_volume_is_explicit_and_read_only(tmp_path: Path) -> None:
    module = station()
    env = tmp_path / "station.env"
    env.write_text("AELEV_DSS_MODEL_MODULE_TLS_VOLUME=owner_fixture_tls\n")
    command = module._compose("/usr/bin/docker", "unix:///run/docker.sock", env)
    assert command[-2:] == ["-f", str(ROOT / "compose.compute.volume.yml")]
    model = configuration("registry.example/provider@sha256:" + "a" * 64)
    model["volumes"] = {"tls": {"name": "owner_fixture_tls", "external": True}}
    service = model["services"]["deep-screening-model-module"]
    service["volumes"].append(
        {
            "type": "volume",
            "source": "tls",
            "target": "/run/secrets/model-module",
            "read_only": True,
        }
    )
    module._directory_inputs(model)
    service["volumes"][-1]["read_only"] = False
    with pytest.raises(RuntimeError, match="TLS_DIRECTORY_REQUIRED"):
        module._directory_inputs(model)


@pytest.mark.parametrize(
    "value",
    ["../foreign", "tls,other", "name\nAELEV_DSS_MODEL_MODULE_TLS_VOLUME=second"],
)
def test_invalid_or_ambiguous_tls_volume_is_refused(tmp_path: Path, value: str) -> None:
    module = station()
    env = tmp_path / "station.env"
    env.write_text("AELEV_DSS_MODEL_MODULE_TLS_VOLUME=" + value + "\n")
    with pytest.raises(RuntimeError, match="TLS_VOLUME_INVALID"):
        module._compose("/usr/bin/docker", "unix:///run/docker.sock", env)


def test_unix_and_windows_entries_expose_same_lifecycle() -> None:
    unix = (ROOT / "compute-runtime" / "bootstrap.sh").read_text()
    windows = (ROOT / "compute-runtime" / "bootstrap.ps1").read_text()
    source = (ROOT / "compute-runtime" / "station.py").read_text()
    for action in ("doctor", "prepare", "start", "status", "stop"):
        assert action in source
    assert "station.py" in unix
    assert "station.py" in windows


@pytest.mark.parametrize(
    "value",
    [
        "relative.json",
        "/foreign/settings.json",
        "/run/secrets/model-module/../settings.json",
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
    monkeypatch.setattr(module, "_execute", Mock(return_value=json.dumps(model)))
    with pytest.raises(RuntimeError, match="PROVIDER_OVERRIDE_FORBIDDEN"):
        module._configuration(["docker"])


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

    monkeypatch.setattr(module, "_docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module, "_local_engine", Mock(return_value=({}, "unix:///run/docker.sock"))
    )
    monkeypatch.setattr(module, "_execute", execute)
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
                "io.aelev.owner": "deep-screening",
                "io.aelev.deep-screening.compute-contract": "opaque-provider-v1",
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
    monkeypatch.setattr(module, "_execute", execute)
    monkeypatch.setattr(module, "_docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module,
        "_local_engine",
        Mock(return_value=({"Architecture": "aarch64"}, "unix:///run/docker.sock")),
    )
    monkeypatch.setattr(module, "_directory_inputs", Mock())
    with pytest.raises(RuntimeError, match="PINNED_IMAGE_REQUIRED"):
        module._configuration(["docker"])
    module.run(action, env, 10, allow_local_image_ids=True)
    assert all("pull" not in call for call in calls)
    if action == "start":
        assert calls[-1][calls[-1].index("up") + 1 :][:2] == ["--pull", "never"]
    inspected["Id"] = "sha256:" + "c" * 64
    with pytest.raises(RuntimeError, match="LOCAL_IMAGE_INVALID"):
        module.run(action, env, 10, allow_local_image_ids=True)
