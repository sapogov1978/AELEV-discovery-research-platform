"""CPU/CUDA orchestration and exact GPU guards; never a fake hardware claim."""

from __future__ import annotations

import base64
import copy
import json
import shutil
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_compute_operator import fixture as compute_fixture
from test_installation_compute_operator import run
from test_installation_identity_import import imported
from test_installation_identity_operator import fixture as identity_fixture
from test_installation_plan import public_plan

from advance_screening import installation_compute_configuration as configuration
from advance_screening import installation_container_api as api
from advance_screening import installation_identity_operator as identities
from advance_screening.compute_selection import validate
from advance_screening.installation_plan import Plan

REGISTERED_COMPUTE = compute_fixture
REGISTERED_IMPORT = imported
REGISTERED_IDENTITY = identity_fixture
GPU = "GPU-12345678-1234-1234-1234-123456789abc"


def plan(backend: str) -> Plan:
    value = public_plan()
    value["compute"]["backend"] = backend
    value["compute"]["training"] = backend == "cuda"
    return Plan.model_validate(value)


@pytest.mark.parametrize("backend", ["cpu", "cuda"])
def test_real_compose_matches_one_container_profile(backend: str) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required")
    selected = plan(backend)
    release = {"gpu_id": GPU} if backend == "cuda" else {}
    resolved = configuration.resolve(selected, release)
    before = copy.deepcopy(resolved)
    result = configuration.compile_model(
        resolved,
        selected,
        {
            "installer": "sha256:" + "a" * 64,
            "compute": "sha256:" + "b" * 64,
        },
        release,
    )
    assert resolved == before
    assert set(result["services"]) == configuration.CONTAINER_SERVICES
    assert "advance-screening-native-plan" not in result["volumes"]
    assert all(
        m["type"] == "volume"
        for service in result["services"].values()
        for m in service["volumes"]
    )
    runtime = result["services"]["advance-screening-compute-runtime"]
    runtime["labels"][
        "com.docker.compose.service"
    ] = "advance-screening-compute-runtime"
    spec = api.specification(runtime, result, labels=runtime["labels"], compute=True)
    if backend == "cuda":
        assert spec["HostConfig"]["DeviceRequests"] == [
            {
                "Driver": "nvidia",
                "Count": 0,
                "DeviceIDs": [GPU],
                "Capabilities": [["gpu"]],
                "Options": {},
            }
        ]
    else:
        assert "DeviceRequests" not in spec["HostConfig"]


@pytest.mark.parametrize(
    "change", ["all", "count", "driver", "capabilities", "extra", "two"]
)
def test_gpu_request_never_expands_to_all_or_other_capabilities(change: str) -> None:
    device: dict[str, Any] = {
        "driver": "nvidia",
        "device_ids": [GPU],
        "capabilities": ["gpu"],
    }
    if change == "all":
        device["device_ids"] = ["all"]
    elif change == "count":
        device["count"] = -1
    elif change == "two":
        device["device_ids"] *= 2
    else:
        device[change] = "wrong"
    with pytest.raises(ValueError):
        api.device_requests(
            {"deploy": {"resources": {"reservations": {"devices": [device]}}}},
            compute=True,
        )


def test_gpu_is_rejected_for_control_roles_and_raw_engine_scope() -> None:
    service = {
        "deploy": {
            "resources": {
                "reservations": {
                    "devices": [
                        {
                            "driver": "nvidia",
                            "device_ids": [GPU],
                            "capabilities": ["gpu"],
                        }
                    ]
                }
            }
        }
    }
    with pytest.raises(ValueError):
        api.device_requests(service, compute=False)
    request = api.device_requests(service, compute=True)
    api.validate_device_requests(request, compute=True)
    invalid_requests: list[list[dict[str, Any]]] = [
        [],
        [{**request[0], "Count": -1}],
        [{**request[0], "DeviceIDs": []}],
        [{**request[0], "Options": {"anything": "yes"}}],
    ]
    for bad in invalid_requests:
        if not bad:
            continue
        with pytest.raises(ValueError):
            api.validate_device_requests(bad, compute=True)
    with pytest.raises(ValueError):
        api.validate_device_requests(request, compute=False)


def test_container_prepare_stages_one_gpu_and_no_native_plan(
    compute_fixture: dict[str, Any],
) -> None:
    fixture = compute_fixture
    fixture["document"]["plan"]["compute"]["backend"] = "cuda"
    fixture["document"]["release"] = {"gpu_id": GPU}
    fixture["metadata"]["sha256:" + "b" * 64]["Cmd"] = ["serve"]
    for image in fixture["metadata"].values():
        image["Labels"]["io.aelev.asc.compute-container"] = "1"
    result = run(fixture)
    assert result["code"] == "ASC_INSTALL_COMPUTE_CONTAINER_STARTED_READINESS_REQUIRED"
    assert result["native_plan"] is None
    commands = fixture["engine"].commands
    assert not any("advance_screening.installation_native" in c for c in commands)
    weights = next(c for c in commands if "advance_screening.compute_bootstrap" in c)
    assert weights[weights.index("--gpus") + 1] == "device=" + GPU
    assert "--privileged" not in weights and "--selection-stdin" in weights
    assert not any("native-plan" in volume for volume in fixture["engine"].volumes)


def test_prepared_container_can_start_later_without_changed_release(
    compute_fixture: dict[str, Any],
) -> None:
    fixture = compute_fixture
    fixture["document"]["plan"]["compute"].update(backend="cpu", training=False)
    fixture["document"]["release"] = {}
    fixture["document"]["start"] = False
    fixture["metadata"]["sha256:" + "b" * 64]["Cmd"] = ["serve"]
    for image in fixture["metadata"].values():
        image["Labels"]["io.aelev.asc.compute-container"] = "1"
    prepared = run(fixture)
    assert prepared["code"] == "ASC_INSTALL_COMPUTE_CONTAINER_PREPARED_NOT_STARTED"
    assert not prepared["runtime_started"]
    fixture["started"].assert_not_called()
    fixture["document"]["start"] = True
    started = run(fixture)
    assert started["generation"] == prepared["generation"]
    assert started["runtime_started"] and not started["model_ready"]


@pytest.mark.parametrize(
    "backend,release",
    [
        ("cpu", {}),
        ("cuda", {"gpu_id": "all"}),
        ("cuda", {"gpu_id": GPU, "privileged": True}),
    ],
)
def test_invalid_container_plan_cannot_authorize_or_start(
    compute_fixture: dict[str, Any], backend: str, release: dict[str, Any]
) -> None:
    fixture = compute_fixture
    fixture["document"]["plan"]["compute"]["backend"] = backend
    fixture["document"]["release"] = release
    with pytest.raises(ValueError):
        run(fixture)
    fixture["identity"].assert_not_called()
    fixture["started"].assert_not_called()


def test_cpu_cannot_silently_advertise_training_or_a_gpu() -> None:
    with pytest.raises(ValueError):
        validate(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "backend": "cpu",
                "devices": [],
                "training": True,
            }
        )
    with pytest.raises(ValueError):
        configuration.container_selection(plan("cpu"), {"gpu_id": GPU})


def test_existing_agent_does_not_need_expired_bootstrap(
    imported: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = imported
    first = identities.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )
    expires = json.loads(
        base64.b64decode(fixture["document"]["bootstrap"]["receipt.json"])
    )["expires_at"]
    monkeypatch.setattr(identities.time, "time", lambda: expires + 1)
    fixture["document"].pop("bootstrap")
    fixture["document"]["action"] = "existing-agent"
    fixture["steps"].clear()
    second = identities.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )
    assert first == second
    assert fixture["steps"] == ["agent-existing", "verify"]


def test_private_export_pipe_disables_docker_logging(
    identity_fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = identity_fixture
    selected = Plan.model_validate(fixture["document"]["plan"])
    image = "sha256:" + "a" * 64
    fixture["configurations"][image]["Labels"]["io.aelev.asc.identity-import"] = "1"
    docker = fixture["docker"]
    monkeypatch.setattr(docker, "require_idle", lambda: None)
    monkeypatch.setattr(
        docker,
        "spire_resource",
        Mock(
            return_value={
                "Name": selected.spire.project
                + "_bootstrap-export-"
                + selected.installation_id
            }
        ),
    )
    execute = Mock(return_value=b"{}")
    monkeypatch.setattr(docker, "_execute", execute)
    assert docker.bootstrap_package(selected, selected.installation_id, image) == {}
    arguments = execute.call_args.args[0]
    assert arguments[arguments.index("--log-driver") + 1] == "none"
    assert arguments[arguments.index("--network") + 1] == "none"
    assert not any("docker.sock" in item for item in arguments)
