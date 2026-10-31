"""Migration retains exact per-role routes, never a union or same-name adoption."""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_inventory import fixture as inventory_fixture

from advance_screening import installation_container_api as api
from advance_screening import installation_networks as networks
from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import ROLES, collect


def network_fixture() -> dict[str, Any]:
    records = {
        name: {
            "Name": name,
            "Id": digit * 64,
            "Driver": "bridge",
            "Scope": "local",
            "Internal": name == "own-telemetry",
            "EnableIPv6": False,
            "Attachable": False,
            "Ingress": False,
            "IPAM": {"Driver": "default", "Config": [{"Subnet": subnet}]},
            "Options": {},
            "Labels": {"com.docker.compose.network": name},
        }
        for name, digit, subnet in (
            ("provider-kafka", "b", "172.22.0.0/16"),
            ("provider-postgresql", "c", "172.23.0.0/16"),
            ("own-telemetry", "d", "172.24.0.0/16"),
        )
    }
    return {
        "networks": records,
        "roles": {
            role: {
                name: {
                    "network_id": records[name]["Id"],
                    "aliases": ["advance-screening-" + role],
                }
                for name in (
                    ("provider-kafka", "own-telemetry")
                    if role in {"consumer", "outbox"}
                    else ("provider-postgresql", "own-telemetry")
                )
            }
            for role in sorted(ROLES)
        },
    }


def test_capture_reads_only_exact_own_endpoints_and_public_metadata() -> None:
    docker, request, records, calls = inventory_fixture()
    inventory = collect(docker, request)
    proof = network_fixture()
    for row in inventory["containers"]:
        endpoints: dict[str, Any] = {}
        for name, endpoint in proof["roles"][row["role"]].items():
            endpoints[name] = {
                "NetworkID": endpoint["network_id"],
                "EndpointID": row["container_id"],
                "Aliases": endpoint["aliases"] * 2,
            }
            proof["networks"][name].setdefault("Containers", {})[
                row["container_id"]
            ] = {"EndpointID": row["container_id"]}
        records[row["container_id"]]["NetworkSettings"] = {"Networks": endpoints}

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        assert payload is None
        calls.append(list(arguments))
        if arguments[0] == "info":
            return b'{"ID":"test-engine","OSType":"linux"}'
        if list(arguments)[:2] == ["network", "inspect"]:
            return json.dumps(proof["networks"][arguments[-1]]).encode()
        assert list(arguments)[:2] == ["container", "inspect"]
        return json.dumps(records[arguments[-1]]).encode()

    docker = Docker(
        docker.project, docker.installation_id, "test-engine", executor=execute
    )
    result = networks.capture(docker, inventory)
    assert result["roles"] == proof["roles"]
    assert all("Containers" not in row for row in result["networks"].values())
    assert {call[0] for call in calls} <= {"info", "container", "network"}
    records[inventory["containers"][0]["container_id"]]["NetworkSettings"]["Networks"][
        next(iter(result["roles"][inventory["containers"][0]["role"]]))
    ]["IPAMConfig"] = {"IPv4Address": "172.22.0.99"}
    with pytest.raises(ValueError, match="SOURCE_NETWORK_CHANGED"):
        networks.capture(docker, inventory)


@pytest.mark.parametrize("changed", ["id", "internal", "options", "missing"])
def test_network_drift_is_not_adopted(changed: str) -> None:
    proof = network_fixture()
    current = copy.deepcopy(proof["networks"])
    if changed == "id":
        current["provider-kafka"]["Id"] = "e" * 64
    elif changed == "internal":
        current["provider-kafka"]["Internal"] = True
    elif changed == "options":
        current["provider-kafka"]["Options"]["new"] = "different"
    else:
        current.pop("provider-kafka")
    docker = Mock()

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        assert kind == "network"
        return current.get(name)

    docker.inspect.side_effect = inspect
    with pytest.raises(ValueError, match="SOURCE_NETWORK_CHANGED"):
        networks.verify(docker, proof)
    assert all(call.args[0] == "network" for call in docker.inspect.call_args_list)


def test_role_memberships_are_preserved_without_cross_role_access() -> None:
    proof = network_fixture()
    model: dict[str, Any] = {
        "networks": {},
        "services": {"advance-screening-" + role: {} for role in ROLES},
    }
    networks.preserve(model, proof)
    assert networks.identifiers(model, "worker") == {
        "provider-postgresql": "c" * 64,
        "own-telemetry": "d" * 64,
    }
    assert "provider-kafka" not in networks.identifiers(model, "worker")
    assert "provider-kafka" in networks.identifiers(model, "outbox")
    for role, endpoints in proof["roles"].items():
        actual = model["services"]["advance-screening-" + role]["networks"]
        assert {
            model["networks"][name]["name"]: value["aliases"]
            for name, value in actual.items()
        } == {name: row["aliases"] for name, row in endpoints.items()}


@pytest.mark.parametrize("defect", ["extra-role", "extra-network", "id", "alias"])
def test_incomplete_or_extended_projection_is_rejected(defect: str) -> None:
    proof = network_fixture()
    if defect == "extra-role":
        proof["roles"]["foreign"] = proof["roles"]["worker"]
    elif defect == "extra-network":
        proof["roles"]["worker"]["foreign"] = {}
    elif defect == "id":
        proof["roles"]["worker"]["own-telemetry"]["network_id"] = "e" * 64
    else:
        proof["roles"]["worker"]["own-telemetry"]["aliases"] = ["bad\nname"]
    with pytest.raises(ValueError, match="SOURCE_NETWORK"):
        networks.checked(proof)


def test_create_requires_pinned_network_id_not_just_permitted_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_installation_container_api import INSTALLATION, PROJECT, fixture

    service, model, labels = fixture()
    body = api.specification(service, model, labels=labels)
    body["HostConfig"]["NetworkMode"] = "provider-kafka"
    body["NetworkingConfig"]["EndpointsConfig"] = {
        "provider-kafka": {"Aliases": ["worker"], "NetworkID": "b" * 64}
    }
    connection = Mock()
    response = connection.getresponse.return_value
    response.status, response.read.return_value = 201, b'{"Id":"' + b"a" * 64 + b'"}'
    factory = Mock(return_value=connection)
    monkeypatch.setattr(api, "Connection", factory)
    with pytest.raises(ValueError, match="CREATE_SCOPE_INVALID"):
        api.create("worker-proof", body, PROJECT, INSTALLATION)
    assert not factory.called
    assert (
        api.create(
            "worker-proof",
            body,
            PROJECT,
            INSTALLATION,
            preserved_networks={"provider-kafka": "b" * 64},
        )["Id"]
        == "a" * 64
    )
    endpoint = body["NetworkingConfig"]["EndpointsConfig"]["provider-kafka"]
    endpoint["NetworkID"] = "c" * 64
    factory.reset_mock()
    with pytest.raises(ValueError, match="CREATE_SCOPE_INVALID"):
        api.create(
            "worker-proof",
            body,
            PROJECT,
            INSTALLATION,
            preserved_networks={"provider-kafka": "b" * 64},
        )
    assert not factory.called
