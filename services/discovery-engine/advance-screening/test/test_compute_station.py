"""Advance compute station admits only one opaque immutable provider."""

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
        "advance_compute_station", ROOT / "compute-runtime" / "station.py"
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
    for forbidden in ("environment:", "command:", "entrypoint:", "Qwen", "LoRA"):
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


def native_model(policy: str = "/operator/identity.json") -> dict[str, Any]:
    value: dict[str, Any] = configuration(
        "registry.example/provider@sha256:" + "a" * 64
    )
    service = value["services"]["advance-screening-compute-provider"]
    service["volumes"] = [
        {
            "type": "volume",
            "source": "compute-provider-svid",
            "target": "/run/secrets/compute-provider",
            "read_only": True,
            "volume": {"nocopy": True},
        },
        {
            "type": "bind",
            "source": policy,
            "target": "/run/secrets/compute-provider/identity.json",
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
    mounts = value["services"]["advance-screening-compute-provider"]["volumes"]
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
    monkeypatch.setattr(module, "execute", Mock(return_value=json.dumps(value)))
    if damage is None:
        assert module.configuration(["docker"], True)["volumes"][
            "compute-provider-svid"
        ]["external"]
    else:
        with pytest.raises(
            RuntimeError, match="(NATIVE_IDENTITY_MOUNTS|PROVIDER_RUNTIME)_INVALID"
        ):
            module.configuration(["docker"], True)


def test_native_preflight_never_adopts_a_foreign_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = station()
    policy = tmp_path / "identity.json"
    policy.write_text('{"delivery":"spire-file-v1"}')
    value = native_model(str(policy))
    monkeypatch.setattr(
        module,
        "execute",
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
        module.native_inputs("/usr/bin/docker", "unix:///run/docker.sock", value)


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

    monkeypatch.setattr(module, "docker", Mock(return_value="/usr/bin/docker"))
    monkeypatch.setattr(
        module, "local_engine", Mock(return_value=({}, "unix:///run/docker.sock"))
    )
    monkeypatch.setattr(module, "execute", execute)
    module.run("stop", env, 10, True)
    assert calls[-1][-3:] == ["stop", "--timeout", "10"]
    assert all("up" not in call and "inspect" not in call for call in calls)
    assert all(str(module.NATIVE_COMPOSE) in call for call in calls)
