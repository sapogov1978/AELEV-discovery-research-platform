"""Public binding preparation cannot renew rights or touch runtime roles."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from test_installation_workflow import setup

from advance_screening import installation_egress_binding as binding
from advance_screening import installation_prepare_cli as configuration
from advance_screening import installation_workflow as workflow
from advance_screening.installation_bindings import ExistingBindings, derive
from advance_screening.installation_docker import Docker
from advance_screening.json_codec import encode


def inventory() -> dict[str, Any]:
    return {
        "containers": [
            {
                "role": "worker",
                "mounts": [
                    {
                        "type": "bind",
                        "source": "/owner/secrets/egress",
                        "target": "/run/secrets/egress",
                        "read_only": True,
                    },
                    {
                        "type": "bind",
                        "source": "/owner/secrets/status",
                        "target": "/run/egress-status",
                        "read_only": True,
                    },
                ],
            }
        ]
    }


def test_source_paths_do_not_interpret_a_volume_as_a_native_directory() -> None:
    value = inventory()
    assert binding.source_paths(value, "owner-test") == {
        "egress": "/owner/secrets/egress",
        "egress-status": "/owner/secrets/status",
    }
    for row, role in zip(
        value["containers"][0]["mounts"], ("egress", "egress-status"), strict=True
    ):
        row.update(type="volume", source="owner-test_" + role)
    assert binding.source_paths(value, "owner-test") == {
        "egress": None,
        "egress-status": None,
    }


def test_status_report_is_read_by_api_not_necessarily_worker() -> None:
    value = inventory()
    report = value["containers"][0]["mounts"].pop()
    value["containers"].append({"role": "api", "mounts": [report]})
    assert binding.source_paths(value, "owner-test") == {
        "egress": "/owner/secrets/egress",
        "egress-status": "/owner/secrets/status",
    }
    value["containers"][0]["mounts"].append(copy.deepcopy(report))
    assert (
        binding.source_paths(value, "owner-test")["egress-status"] == report["source"]
    )


@pytest.mark.parametrize(
    "defect", ["different", "writable", "duplicate", "api", "foreign", "missing"]
)
def test_api_status_source_cannot_hide_ambiguity_or_foreign_material(
    defect: str,
) -> None:
    value = inventory()
    report = copy.deepcopy(value["containers"][0]["mounts"][-1])
    member: dict[str, Any] = {"role": "api", "mounts": [report]}
    value["containers"].append(member)
    if defect == "different":
        report["source"] = "/other/report"
    elif defect == "writable":
        report["read_only"] = False
    elif defect == "duplicate":
        member["mounts"].append(copy.deepcopy(report))
    elif defect == "api":
        value["containers"].append(copy.deepcopy(member))
    elif defect == "foreign":
        report.update(type="volume", source="other_egress-status")
    elif defect == "missing":
        value["containers"][0]["mounts"].pop()
        member["mounts"] = []
    with pytest.raises(ValueError, match="BINDING_SOURCE_INVALID"):
        binding.source_paths(value, "owner-test")


@pytest.mark.parametrize(
    "source",
    [r"C:\owner\egress", "/run/desktop/mnt/host/c/owner/egress"],
)
def test_source_paths_preserve_native_mapping_for_explicit_verification(
    source: str,
) -> None:
    value = inventory()
    value["containers"][0]["mounts"][0]["source"] = source
    assert binding.source_paths(value, "owner-test")["egress"] == source


@pytest.mark.parametrize(
    "case",
    ["worker", "missing", "duplicate", "writable", "foreign", "relative", "up", "lf"],
)
def test_ambiguous_or_foreign_sources_fail_closed(case: str) -> None:
    value = inventory()
    member = value["containers"][0]
    mount = member["mounts"][0]
    if case == "worker":
        value["containers"].append(copy.deepcopy(member))
    elif case == "missing":
        member["mounts"].pop(0)
    elif case == "duplicate":
        member["mounts"].append(copy.deepcopy(mount))
    elif case == "writable":
        mount["read_only"] = False
    elif case == "foreign":
        mount.update(type="volume", source="another_egress")
    else:
        mount["source"] = {
            "relative": "relative",
            "up": "/owner/../other",
            "lf": "/owner\n",
        }[case]
    with pytest.raises(ValueError, match="BINDING_SOURCE_INVALID"):
        binding.source_paths(value, "owner-test")


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    worker = next(
        row for row in document["inventory"]["containers"] if row["role"] == "worker"
    )
    worker["mounts"].extend(inventory()["containers"][0]["mounts"])
    original = workflow.capture(docker, document["inventory"])
    public = original.public()
    projection = derive(
        document["inventory"],
        public["ui"],
        original.release,
        public["source_artifacts"],
        public["state_volumes"],
        public["source_networks"],
    )

    def capture(_: Docker, _inventory: dict[str, Any]) -> ExistingBindings:
        return projection

    monkeypatch.setattr(workflow, "capture", capture)
    monkeypatch.setattr(configuration, "capture", capture)
    workflow.run(document, "test-engine", root, docker=docker)
    execute = engine
    description = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "code": "ASC_INSTALL_EGRESS_BINDING_VERIFIED",
        "identity": "spiffe://fixture/advance",
        "ca_sha256": "a" * 64,
    }
    calls: list[list[str]] = []

    def extended(arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[:2] == ["image", "inspect"]:
            value = json.loads(execute(arguments, payload))
            value["Config"]["Labels"].update(
                {
                    "io.aelev.asc.egress-delivery": "1",
                    "io.aelev.asc.egress-binding": "1",
                }
            )
            return encode(value)
        if (
            args[0] == "run"
            and "advance_screening.installation_egress_delivery" in args
        ):
            assert payload is None
            calls.append(args)
            return encode(description)
        return execute(arguments, payload)

    monkeypatch.setattr(docker, "_execute", extended)
    return dict(
        document=document,
        docker=docker,
        engine=engine,
        root=root,
        description=description,
        calls=calls,
    )


def run(data: dict[str, Any]) -> dict[str, Any]:
    return binding.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "egress-binding-prepare",
            "preparation": data["document"],
        },
        data["docker"],
        "test-engine",
        data["root"],
    )


def test_binding_uses_sealed_preparation_and_only_own_read_only_keystore(
    fixture: dict[str, Any],
) -> None:
    count = len(fixture["engine"].commands)
    value = run(fixture)
    assert run(fixture) == value
    assert value["identity"] == fixture["description"]["identity"]
    assert value["source_paths"] == binding.source_paths(inventory(), "unused")
    assert not value["queue_resumed"] and not value["installation_ready"]
    for args in fixture["calls"]:
        mounts = [args[i + 1] for i, item in enumerate(args) if item == "--mount"]
        assert len(mounts) == 1 and mounts[0].endswith(",readonly")
        assert "target=/var/lib/aelev-egress" in mounts[0]
        assert args[args.index("--network") + 1] == "none"
        assert "--describe" in args
    assert fixture["docker"].resource_name("egress-status") in fixture["engine"].volumes
    assert not any(
        args[0] in {"start", "stop", "restart", "rm", "exec"} or "compose" in args
        for args in fixture["engine"].commands[count:]
    )
    assert fixture["engine"].dumps == fixture["engine"].restorations == 1


@pytest.mark.parametrize("case", ["owner", "identity", "trust", "extra", "boolean"])
def test_invalid_public_description_never_creates_status_volume(
    fixture: dict[str, Any],
    case: str,
) -> None:
    description = fixture["description"]
    key, value = {
        "owner": ("installation_id", "foreign"),
        "identity": ("identity", "not-an-identity"),
        "trust": ("ca_sha256", "wrong"),
        "extra": ("client.key", "must-not-leak"),
        "boolean": ("schema_version", True),
    }[case]
    description[key] = value
    with pytest.raises(ValueError, match="BINDING_RESPONSE_INVALID"):
        run(fixture)
    assert (
        fixture["docker"].resource_name("egress-status")
        not in fixture["engine"].volumes
    )


@pytest.mark.parametrize(
    "case", ["write", "foreign", "payload", "network", "old-helper"]
)
def test_description_task_cannot_expand_its_docker_scope(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    docker = fixture["docker"]
    selected: dict[str, Any] = dict(
        image_id="sha256:" + "d" * 64,
        module="advance_screening.installation_egress_delivery",
        arguments=["--describe", "--installation-id", docker.installation_id],
        volumes=[
            (docker.resource_name("egress"), "egress", "/var/lib/aelev-egress", True)
        ],
    )
    if case in {"write", "foreign"}:
        selected["volumes"] = [
            (
                (
                    "foreign_egress"
                    if case == "foreign"
                    else docker.resource_name("egress")
                ),
                "egress",
                "/var/lib/aelev-egress",
                case != "write",
            )
        ]
    elif case == "payload":
        selected["payload"] = b"{}"
    elif case == "network":
        selected["network_role"] = "access"
    else:
        inspect = docker.inspect

        def old(kind: str, name: str) -> dict[str, Any] | None:
            value = inspect(kind, name)
            if kind == "image" and value:
                value["Config"]["Labels"].pop("io.aelev.asc.egress-binding", None)
            return value

        monkeypatch.setattr(docker, "inspect", old)
    with pytest.raises(ValueError, match="EGRESS_DELIVERY_SCOPE_INVALID"):
        docker.task(**selected)
    assert fixture["calls"] == []


def test_deployment_input_needs_no_manual_inventory_or_model_probe(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from advance_screening import installation_deployment, installation_inventory

    discovered = Mock(return_value=fixture["document"]["inventory"])
    probe = Mock(side_effect=AssertionError("binding must not contact a model"))
    monkeypatch.setattr(installation_inventory, "discover", discovered)
    monkeypatch.setattr(installation_deployment, "initial_probe", probe)
    request = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "deployment-egress-prepare",
        "deployment": {
            key: value
            for key, value in fixture["document"].items()
            if key != "inventory"
        },
    }
    result = binding.from_deployment(
        request, fixture["docker"], "test-engine", fixture["root"]
    )
    assert (
        binding.from_deployment(
            request, fixture["docker"], "test-engine", fixture["root"]
        )
        == result
    )
    assert discovered.call_count == 1 and not probe.called
    assert fixture["engine"].dumps == fixture["engine"].restorations == 1
    assert not result["installation_ready"] and not result["queue_resumed"]


def test_changed_frozen_inventory_cannot_be_rebound(fixture: dict[str, Any]) -> None:
    worker = next(
        row
        for row in fixture["document"]["inventory"]["containers"]
        if row["role"] == "worker"
    )
    worker["mounts"][-1]["source"] = "/another/status"
    with pytest.raises(ValueError):
        run(fixture)
    assert fixture["calls"] == []
    assert (
        fixture["docker"].resource_name("egress-status")
        not in fixture["engine"].volumes
    )


def test_interrupted_parent_keeps_first_inventory_and_resumes_existing_children(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from advance_screening import installation_inventory

    next(
        fixture["root"].glob("existing-preparation/*/preparation-result.json")
    ).unlink()
    discovered = Mock(return_value=fixture["document"]["inventory"])
    monkeypatch.setattr(installation_inventory, "discover", discovered)
    original = binding.workflow.run
    count = [0]

    def interrupted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        count[0] += 1
        if count[0] == 1:
            raise ValueError("ASC_INSTALL_TASK_OBSERVATION_LOST")
        return original(*args, **kwargs)

    monkeypatch.setattr(binding.workflow, "run", interrupted)
    request = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "deployment-egress-prepare",
        "deployment": {
            key: value
            for key, value in fixture["document"].items()
            if key != "inventory"
        },
    }
    with pytest.raises(ValueError, match="OBSERVATION_LOST"):
        binding.from_deployment(
            request, fixture["docker"], "test-engine", fixture["root"]
        )
    assert list(fixture["root"].glob("egress-deployments/*/preparation.json"))
    result = binding.from_deployment(
        request, fixture["docker"], "test-engine", fixture["root"]
    )
    assert result["code"] == "ASC_INSTALL_EGRESS_BINDING_PREPARED"
    assert discovered.call_count == 1 and count[0] == 2
    assert fixture["engine"].dumps == fixture["engine"].restorations == 1
