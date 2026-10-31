"""One compiled service maps to one scoped Engine API create, not a shell."""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening import installation_container_api as api

IMAGE = "sha256:" + "a" * 64
PROJECT = "asc-proof"
INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def fixture() -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": INSTALLATION,
        "io.aelev.project": PROJECT,
        "com.docker.compose.project": PROJECT,
        "com.docker.compose.service": "advance-screening-worker",
    }
    service = {
        "image": IMAGE,
        "container_name": "worker-proof",
        "read_only": True,
        "restart": "no",
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "group_add": ["10001"],
        "entrypoint": ["python", "-m", "advance_screening.runtime"],
        "command": ["worker"],
        "environment": {"AELEV_ASC_MODEL_FILE": "/run/model/qwen-review.json"},
        "tmpfs": ["/tmp:size=32m,mode=1777"],
        "mem_limit": "402653184",
        "stop_grace_period": "30s",
        "healthcheck": {
            "test": ["CMD", "python", "-S", "-m", "advance_screening.health_signal"],
            "interval": "10s",
            "timeout": "5s",
            "retries": 6,
        },
        "volumes": [
            {
                "type": "volume",
                "source": "client",
                "target": "/run/qwen",
                "read_only": True,
                "volume": {"subpath": "qwen"},
            }
        ],
        "networks": {"access": {}, "telemetry": {"aliases": ["sender-client"]}},
    }
    model = {
        "volumes": {"client": {"name": PROJECT + "_qwen-client", "external": True}},
        "networks": {
            n: {"name": PROJECT + "_" + n, "external": True}
            for n in ("access", "telemetry")
        },
    }
    return service, model, labels


def test_exact_exec_healthcheck_subpath_and_both_networks_are_preserved() -> None:
    service, model, labels = fixture()
    body = api.specification(service, model, labels=labels)
    assert body["Healthcheck"]["Test"] == service["healthcheck"]["test"]
    assert body["Healthcheck"]["Interval"] == 10**10 and body["StopTimeout"] == 30
    assert body["HostConfig"]["Mounts"][0]["VolumeOptions"] == {
        "NoCopy": True,
        "Subpath": "qwen",
    }
    assert set(body["NetworkingConfig"]["EndpointsConfig"]) == {
        PROJECT + "_access",
        PROJECT + "_telemetry",
    }
    assert "Binds" not in body["HostConfig"]
    assert body["HostConfig"]["Tmpfs"] == {"/tmp": "size=32m,mode=1777"}


@pytest.mark.parametrize(
    "mounts",
    [
        ["/tmp:size=32m", "mode=1777"],
        ["/tmp", "/tmp:size=64m"],
        ["relative"],
        ["/"],
        ["/tmp/../run"],
        ["/tmp/./run"],
        ["/tmp//run"],
        ["/tmp/"],
        ["/tmp:mode=1777\n"],
        [None],
    ],
)
def test_invalid_tmpfs_is_rejected_before_docker(mounts: list[Any]) -> None:
    service, model, labels = fixture()
    service["tmpfs"] = mounts
    with pytest.raises(ValueError, match="TMPFS_INVALID"):
        api.specification(service, model, labels=labels)


@pytest.mark.parametrize(
    "field,key",
    [
        ("entrypoint", "Entrypoint"),
        ("command", "Cmd"),
        ("user", "User"),
        ("working_dir", "WorkingDir"),
        ("stop_signal", "StopSignal"),
    ],
)
def test_null_compose_value_inherits_image_instead_of_expectation_of_null(
    field: str, key: str
) -> None:
    service, model, labels = fixture()
    service[field] = None
    assert key not in api.specification(service, model, labels=labels)


@pytest.mark.parametrize(
    "field,key", [("entrypoint", "Entrypoint"), ("command", "Cmd")]
)
def test_explicit_empty_command_is_not_confused_with_null(field: str, key: str) -> None:
    service, model, labels = fixture()
    service[field] = []
    assert api.specification(service, model, labels=labels)[key] == []


@pytest.mark.parametrize("defect", ["unknown", "bind", "subpath", "health"])
def test_unrepresentable_recipe_fails_instead_of_silently_dropping_fields(
    defect: str,
) -> None:
    service, model, labels = fixture()
    if defect == "unknown":
        service["devices"] = ["/dev/all"]
    elif defect == "bind":
        service["volumes"][0]["type"] = "bind"
    elif defect == "subpath":
        service["volumes"][0]["volume"]["subpath"] = "../escape"
    else:
        service["healthcheck"]["unknown-option"] = True
    with pytest.raises(ValueError):
        api.specification(service, model, labels=labels)


def test_only_exact_create_endpoint_and_safe_response_cross_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, model, labels = fixture()
    body = api.specification(service, model, labels=labels)
    client = Mock()
    response = client.getresponse.return_value
    response.status = 201
    response.read.return_value = json.dumps({"Id": "b" * 64, "Warnings": []}).encode()
    factory = Mock(return_value=client)
    monkeypatch.setattr(api, "Connection", factory)
    assert api.create("worker-proof", body, PROJECT, INSTALLATION)["Id"] == "b" * 64
    assert client.request.call_args.args[:2] == (
        "POST",
        "/v1.45/containers/create?name=worker-proof",
    )
    assert json.loads(client.request.call_args.kwargs["body"]) == body
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "defect",
    [
        "owner",
        "project",
        "host-network",
        "privileged",
        "policy",
        "capability",
        "mutable-image",
    ],
)
def test_wrong_scope_is_rejected_before_opening_socket(
    monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    service, model, labels = fixture()
    body = api.specification(service, model, labels=labels)
    if defect == "owner":
        body["Labels"]["io.aelev.owner"] = "other"
    elif defect == "project":
        body["Labels"]["com.docker.compose.project"] = "other"
    elif defect == "host-network":
        body["HostConfig"]["NetworkMode"] = "host"
    elif defect == "privileged":
        body["HostConfig"]["Privileged"] = True
    elif defect == "policy":
        body["HostConfig"]["RestartPolicy"] = {"Name": "always"}
    elif defect == "capability":
        body["HostConfig"]["CapAdd"] = ["SYS_ADMIN"]
    else:
        body["Image"] = "aelev/runtime:latest"
    factory = Mock(side_effect=AssertionError("must not open socket"))
    monkeypatch.setattr(api, "Connection", factory)
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        api.create("worker-proof", body, PROJECT, INSTALLATION)
    assert not factory.called


@pytest.mark.parametrize("failure", ["status", "oversize", "identifier", "transport"])
def test_failed_or_ambiguous_create_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    service, model, labels = fixture()
    body = api.specification(service, model, labels=labels)
    client = Mock()
    response = client.getresponse.return_value
    response.status = 409 if failure == "status" else 201
    response.read.return_value = (
        b"x" * 65537 if failure == "oversize" else b'{"Id":"wrong"}'
    )
    if failure == "transport":
        client.request.side_effect = OSError("private native details")
    monkeypatch.setattr(api, "Connection", Mock(return_value=client))
    with pytest.raises(ValueError, match="CREATE_UNCONFIRMED"):
        api.create("worker-proof", copy.deepcopy(body), PROJECT, INSTALLATION)
    assert client.request.call_count == 1
    client.close.assert_called_once()
