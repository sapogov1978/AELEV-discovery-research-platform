"""Portable compute station admits one immutable opaque provider image."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any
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
    assert "environment:" not in compute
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


def test_unix_and_windows_entries_expose_same_lifecycle() -> None:
    unix = (ROOT / "compute-runtime" / "bootstrap.sh").read_text()
    windows = (ROOT / "compute-runtime" / "bootstrap.ps1").read_text()
    source = (ROOT / "compute-runtime" / "station.py").read_text()
    for action in ("doctor", "prepare", "start", "status", "stop"):
        assert action in source
    assert "station.py" in unix
    assert "station.py" in windows


def native_model(policy: str = "/operator/identity.json") -> dict[str, Any]:
    value: dict[str, Any] = configuration(
        "registry.example/provider@sha256:" + "a" * 64
    )
    service = value["services"]["deep-screening-model-module"]
    service["volumes"] = [
        {
            "type": "volume",
            "source": "compute-provider-svid",
            "target": "/run/secrets/model-module",
            "read_only": True,
            "volume": {"nocopy": True},
        },
        {
            "type": "bind",
            "source": policy,
            "target": "/run/secrets/model-module/identity.json",
            "read_only": True,
            "bind": {"create_host_path": False},
        },
        {
            "type": "bind",
            "source": "/operator/credential.env",
            "target": "/run/secrets/provider/credential.env",
            "read_only": True,
            "bind": {"create_host_path": False},
        },
    ]
    value["volumes"] = {
        "compute-provider-svid": {"name": "fixture-svid", "external": True}
    }
    return value


@pytest.mark.parametrize(
    "damage",
    [
        None,
        "write-svid",
        "write-policy",
        "write-secret",
        "create-volume",
        "copy-volume",
        "missing-policy",
        "extra-mount",
    ],
)
def test_native_source_requires_existing_readonly_scoped_mounts(
    monkeypatch: pytest.MonkeyPatch, damage: str | None
) -> None:
    module = station()
    value = native_model()
    mounts = value["services"]["deep-screening-model-module"]["volumes"]
    if damage in {"write-svid", "write-policy", "write-secret"}:
        mounts[{"write-svid": 0, "write-policy": 1, "write-secret": 2}[damage]][
            "read_only"
        ] = False
    elif damage == "create-volume":
        value["volumes"]["compute-provider-svid"]["external"] = False
    elif damage == "copy-volume":
        mounts[0]["volume"]["nocopy"] = False
    elif damage == "missing-policy":
        mounts.pop(1)
    elif damage == "extra-mount":
        mounts.append(
            {"type": "bind", "source": "/", "target": "/host", "read_only": True}
        )
    monkeypatch.setattr(module, "_execute", Mock(return_value=json.dumps(value)))
    if damage is None:
        assert module._configuration(["docker"], True)["volumes"][
            "compute-provider-svid"
        ]["external"]
    else:
        with pytest.raises(
            RuntimeError, match="(NATIVE_IDENTITY_MOUNTS|PROVIDER_RUNTIME)_INVALID"
        ):
            module._configuration(["docker"], True)


def test_native_preflight_never_adopts_a_foreign_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = station()
    policy = tmp_path / "identity.json"
    policy.write_text('{"delivery":"spire-file-v1"}')
    value = native_model(str(policy))
    monkeypatch.setattr(
        module,
        "_execute",
        Mock(
            return_value=json.dumps(
                [
                    {
                        "Labels": {
                            "io.aelev.owner": "unrelated-owner",
                            "io.aelev.role": "svid",
                        }
                    }
                ]
            )
        ),
    )
    with pytest.raises(RuntimeError, match="NATIVE_SVID_VOLUME_INVALID"):
        module._native_inputs("/usr/bin/docker", "unix:///run/docker.sock", value)


def test_native_stop_does_not_require_the_lost_policy_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = station()
    env = tmp_path / "compute.env"
    env.write_text("FIXTURE=1\n")
    value = native_model(str(tmp_path / "missing-policy.json"))
    calls: list[list[str]] = []

    def execute(arguments: list[str], *, capture: bool = False) -> str:
        calls.append(arguments)
        return json.dumps(value) if "config" in arguments else ""

    monkeypatch.setattr(module, "_docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module, "_local_engine", Mock(return_value=({}, "unix:///run/docker.sock"))
    )
    monkeypatch.setattr(module, "_execute", execute)
    module.run("stop", env, 10, True)
    assert calls[-1][-3:] == ["stop", "--timeout", "10"]
    assert all("up" not in call and "inspect" not in call for call in calls)
    assert all(str(module.NATIVE_COMPOSE) in call for call in calls)
