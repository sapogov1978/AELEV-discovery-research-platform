"""Own identity orchestration delegates token/node mutations to the public tool."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from test_installation_plan import public_plan
from test_installation_preparation import MaterialEngine

from advance_screening import installation_identity_operator as owner
from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import configure
from advance_screening.workload_identity import identity


class IdentityEngine(MaterialEngine):
    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        if arguments[0] == "ps":
            self.commands.append(list(arguments))
            return b""
        args = list(arguments)
        if args[0] == "run" and "advance_screening.installation_spire" in args:
            self.commands.append(args)
            mounts = [args[i + 1] for i, item in enumerate(args) if item == "--mount"]
            locations: dict[str, str] = {}
            for mount in mounts:
                parsed = dict(
                    part.split("=", 1) for part in mount.split(",") if "=" in part
                )
                locations[parsed["target"]] = parsed["source"]
            plan = json.loads(
                (
                    self.root / locations["/var/lib/aelev-spire-plan"] / "plan.json"
                ).read_bytes()
            )
            configure(
                plan,
                self.root / locations["/var/lib/aelev-asc-client"],
                "control",
                verify_only="--check" in args,
            )
            return b""
        return super().__call__(arguments, payload)


def provider_volume(project: str, role: str) -> dict[str, Any]:
    return {
        "Name": project + "_" + role,
        "Driver": "local",
        "Scope": "local",
        "Options": None,
        "Labels": {
            "io.aelev.owner": "infrastructure-spire",
            "io.aelev.installation": project,
            "io.aelev.role": role,
        },
    }


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    plan = Plan.model_validate(public_plan())
    engine = IdentityEngine(tmp_path)
    docker = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=engine
    )
    docker.volume("operator")
    engine.volumes[plan.spire.project + "_installer"] = provider_volume(
        plan.spire.project, "installer"
    )
    images = {
        "installer": "sha256:" + "a" * 64,
        "spire_runtime": "sha256:" + "b" * 64,
        "spire_operator": "sha256:" + "c" * 64,
    }
    configurations: dict[str, Any] = {
        images["installer"]: {
            "Labels": {
                "io.aelev.asc.installation-helper": "1",
                "io.aelev.asc.identity-installation": "2",
            }
        },
        images["spire_runtime"]: {"Entrypoint": ["python", "-m", "aelev_spire"]},
        images["spire_operator"]: {
            "Entrypoint": ["python", "-m", "aelev_spire.installation"]
        },
    }

    def selected(reference: str, **_kw: Any) -> str:
        return images[next(k for k in images if getattr(plan.images, k) == reference)]

    monkeypatch.setattr(docker, "image", selected)
    inspected = docker.inspect

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        return (
            {"Id": name, "Config": configurations[name]}
            if kind == "image"
            else inspected(kind, name)
        )

    monkeypatch.setattr(docker, "inspect", inspect)
    calls: list[tuple[str, str, str]] = []
    state: dict[str, Any] = {"revoked": False, "bad_receipt": False}

    def invoke(
        _plan: Plan, *, role: str, action: str, operation_id: str, **_kw: Any
    ) -> bytes:
        calls.append((role, action, operation_id))
        if state["revoked"]:
            raise ValueError("ASC_INSTALL_SPIRE_OPERATOR_REVOKED")
        if action != "verify":
            return b""
        report = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "environment": plan.environment,
            "role": role,
            "spiffe_id": identity(plan.spire.trust_domain, role, plan.installation_id),
            "identity_ready": True,
            "peer_connection_verified": False,
        }
        if state["bad_receipt"]:
            report["spiffe_id"] = "spiffe://foreign.invalid/other"
        return json.dumps(report).encode()

    monkeypatch.setattr(docker, "spire_task", invoke)
    return {
        "document": {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "role": "control",
        },
        "docker": docker,
        "engine": engine,
        "root": tmp_path / "operator-root",
        "calls": calls,
        "state": state,
        "configurations": configurations,
    }


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return owner.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )


def test_only_requested_identity_and_repeat_preserve_the_exact_right(
    fixture: dict[str, Any],
) -> None:
    first = run(fixture)
    second = run(fixture)
    assert first == second
    assert first["runtime_switched"] is first["queue_resumed"] is False
    assert first["client_configuration_ready"] is True
    assert [v[1] for v in fixture["calls"]] == ["authorize", "agent", "verify"] * 2
    assert {v[0] for v in fixture["calls"]} == {"control"}
    assert len({v[2] for v in fixture["calls"]}) == 1
    assert not any(
        c[0] in {"start", "restart", "stop", "exec"} for c in fixture["engine"].commands
    )
    content = (
        fixture["engine"].root
        / (fixture["docker"].project + "_spire-control-request")
        / "request.json"
    ).read_text()
    assert "join-token" not in content and "private" not in content


def test_compute_is_separate_and_has_its_exact_dns_scope(
    fixture: dict[str, Any],
) -> None:
    control = run(fixture)
    fixture["document"]["role"] = "compute"
    compute = run(fixture)
    assert control["operation_id"] != compute["operation_id"]
    assert compute["client_configuration_ready"] is False
    root = fixture["engine"].root / (
        fixture["docker"].project + "_spire-compute-request"
    )
    assert json.loads((root / "request.json").read_text())["dns_names"] == [
        "compute.example.invalid"
    ]


def test_revocation_is_rechecked_before_reusing_a_live_agent(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    before = {p: p.read_bytes() for p in fixture["root"].rglob("result.json")}
    fixture["state"]["revoked"] = True
    fixture["calls"].clear()
    with pytest.raises(ValueError, match="REVOKED"):
        run(fixture)
    assert [v[1] for v in fixture["calls"]] == ["authorize"]
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_wrong_delivery_never_emits_a_success_receipt(fixture: dict[str, Any]) -> None:
    fixture["state"]["bad_receipt"] = True
    with pytest.raises(ValueError, match="IDENTITY_UNCONFIRMED"):
        run(fixture)
    assert not list(fixture["root"].rglob("result.json"))


def test_changed_identity_scope_cannot_issue_a_new_right(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    fixture["calls"].clear()
    fixture["document"]["plan"]["actor"] = "another-actor"
    with pytest.raises(ValueError, match="CHANGED"):
        run(fixture)
    assert not fixture["calls"]


@pytest.mark.parametrize("change", ["extra", "role", "boolean", "project"])
def test_invalid_requests_cannot_invoke_provider(
    fixture: dict[str, Any], change: str
) -> None:
    doc = fixture["document"]
    if change == "extra":
        doc["shell"] = "not-allowed"
    elif change == "role":
        doc["role"] = "admin"
    elif change == "boolean":
        doc["schema_version"] = True
    else:
        doc["plan"]["control"]["project"] = "another-installation"
    with pytest.raises(ValueError):
        run(fixture)
    assert not fixture["calls"]


@pytest.mark.parametrize("protocol", [None, "1", "3"])
def test_unsupported_helper_stops_before_request_volume(
    fixture: dict[str, Any],
    protocol: str | None,
) -> None:
    labels = fixture["configurations"]["sha256:" + "a" * 64]["Labels"]
    if protocol is None:
        labels.pop("io.aelev.asc.identity-installation")
    else:
        labels["io.aelev.asc.identity-installation"] = protocol
    with pytest.raises(ValueError, match="IMAGE_UNCONFIRMED"):
        run(fixture)
    assert not fixture["calls"]
    assert not fixture["root"].exists()


def test_provider_scope_is_not_adopted_by_name(fixture: dict[str, Any]) -> None:
    plan = fixture["document"]["plan"]
    row = fixture["engine"].volumes[plan["spire"]["project"] + "_installer"]
    row["Labels"]["io.aelev.owner"] = "another-provider"
    with pytest.raises(ValueError, match="RESOURCE_UNCONFIRMED"):
        run(fixture)
    assert not fixture["calls"]


def test_provider_operator_is_not_a_generic_docker_or_shell_task(
    fixture: dict[str, Any],
) -> None:
    docker = fixture["docker"]
    plan = Plan.model_validate(fixture["document"]["plan"])
    with pytest.raises(ValueError, match="TASK_SCOPE"):
        Docker.spire_task(
            docker,
            plan,
            role="admin",
            action="reset",
            operation_id=plan.installation_id,
            images={},
            daemon_id="test-engine",
        )
