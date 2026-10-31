"""A remote node imports one approved identity without the server's storage."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_installation_identity_operator import fixture as identity_fixture
from test_installation_identity_operator import provider_volume, run
from test_installation_identity_transport import invoke, transport

from advance_screening import installation_identity_operator as owner
from advance_screening.installation_identity_import import decode
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import parameters, prepare

REGISTERED_IDENTITY = identity_fixture
REGISTERED_TRANSPORT = transport


def package(plan: Plan, root: Path) -> tuple[dict[str, str], dict[str, Any]]:
    prepare(parameters(plan), root)
    request = json.loads((root / "compute/request.json").read_bytes())
    projection = {
        key: request[key]
        for key in (
            "owner",
            "schema_version",
            "environment",
            "trust_domain",
            "spiffe_id",
            "node_id",
            "server_address",
            "svid_ttl_seconds",
        )
    } | {"server_port": request["server_port"]}
    files = {
        "plan.json": json.dumps(projection).encode(),
        "bundle.crt": b"isolated fixture only",
        "join-token": str(uuid.uuid4()).encode(),
    }
    receipt = {
        "owner": "infrastructure-spire",
        "schema_version": 1,
        "kind": "agent-bootstrap-export",
        "resource_owner": "advance-screening",
        "operation_id": request["operation_id"],
        "node_id": request["node_id"],
        "request_digest": hashlib.sha256(
            json.dumps(request, sort_keys=True).encode()
        ).hexdigest(),
        "expires_at": time.time() + 600,
        "files": {
            name: hashlib.sha256(value).hexdigest() for name, value in files.items()
        },
    }
    files["receipt.json"] = json.dumps(receipt).encode()
    return {
        name: base64.b64encode(value).decode() for name, value in files.items()
    }, request


@pytest.fixture
def imported(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("identity_fixture")
    plan = Plan.model_validate(data["document"]["plan"])
    bootstrap, expected = package(plan, tmp_path / "source")
    data["document"].update(
        role="compute", action="import-bootstrap", bootstrap=bootstrap
    )
    data["request"] = expected
    data["configurations"]["sha256:" + "a" * 64]["Labels"][
        "io.aelev.asc.identity-import"
    ] = "1"
    data["configurations"]["sha256:" + "c" * 64]["Labels"] = {
        "io.aelev.spire.bootstrap-export": "1"
    }
    del data["engine"].volumes[plan.spire.project + "_installer"]
    inspected = data["docker"].inspect

    def inspect(kind: str, name: str) -> Any:
        assert (
            name != plan.spire.project + "_installer"
        ), "No local provider on this node"
        return inspected(kind, name)

    monkeypatch.setattr(data["docker"], "inspect", inspect)
    original = data["docker"].spire_task
    steps: list[str] = []

    def invoke(_plan: Plan, *, role: str, action: str, **kwargs: Any) -> bytes:
        steps.append(action)
        assert action in {"agent-import", "agent-existing", "verify"}
        if action == "verify":
            return original(_plan, role=role, action=action, **kwargs)
        if data["state"]["revoked"]:
            raise ValueError("ASC_INSTALL_SPIRE_INSTALL_READINESS_DEADLINE")
        data["engine"].volumes[plan.agent_project("compute") + "_installer"] = (
            provider_volume(plan.agent_project("compute"), "installer")
        )
        return b""

    monkeypatch.setattr(data["docker"], "spire_task", invoke)
    data["steps"] = steps
    return data


def test_import_and_repeat_do_not_need_a_local_spire_operator(
    imported: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = run(imported)
    assert first["bootstrap_imported"] is True and first["identity_ready"] is True
    assert first["queue_resumed"] is False and first["runtime_switched"] is False
    assert imported["steps"] == ["agent-import", "verify"]
    receipt = json.loads(
        base64.b64decode(imported["document"]["bootstrap"]["receipt.json"])
    )
    monkeypatch.setattr(owner.time, "time", lambda: receipt["expires_at"] + 1)
    second = run(imported)
    assert first == second
    assert imported["steps"] == ["agent-import", "verify", "agent-existing", "verify"]
    assert base64.b64decode(
        imported["document"]["bootstrap"]["join-token"]
    ).decode() not in json.dumps(first)
    commands = imported["engine"].commands
    private = [
        c
        for c in commands
        if c[0] == "run"
        and "--role" not in c
        and any("spire-compute-bootstrap" in arg for arg in c)
    ]
    assert private and all(c[c.index("--user") + 1] == "0:0" for c in private)
    assert all(
        c[c.index("--network") + 1] == "none" and "--cap-add" not in c for c in private
    )


def test_revoked_existing_node_is_not_rebootstrapped(imported: dict[str, Any]) -> None:
    run(imported)
    imported["state"]["revoked"] = True
    with pytest.raises(ValueError, match="READINESS_DEADLINE"):
        run(imported)
    assert imported["steps"] == ["agent-import", "verify", "agent-existing"]


@pytest.mark.parametrize(
    "failure", ["extra", "missing", "trust", "node", "hash", "expiry"]
)
def test_changed_or_foreign_package_is_rejected_before_provider_action(
    imported: dict[str, Any],
    failure: str,
) -> None:
    bootstrap = imported["document"]["bootstrap"]
    if failure == "extra":
        bootstrap["ca.key"] = base64.b64encode(b"must not be accepted").decode()
    elif failure == "missing":
        del bootstrap["receipt.json"]
    elif failure == "trust":
        bootstrap["bundle.crt"] = base64.b64encode(b"different").decode()
    else:
        receipt = json.loads(base64.b64decode(bootstrap["receipt.json"]))
        if failure == "node":
            receipt["node_id"] = str(uuid.uuid4())
        elif failure == "hash":
            receipt["request_digest"] = "f" * 64
        else:
            receipt["expires_at"] = True
        bootstrap["receipt.json"] = base64.b64encode(
            json.dumps(receipt).encode()
        ).decode()
    with pytest.raises(ValueError, match="BOOTSTRAP_PACKAGE_INVALID"):
        run(imported)
    assert not imported["steps"]


def test_token_is_never_exposed_by_invalid_package_error(
    imported: dict[str, Any],
) -> None:
    bootstrap = imported["document"]["bootstrap"]
    token = base64.b64decode(bootstrap["join-token"]).decode()
    bootstrap["plan.json"] = token
    with pytest.raises(
        ValueError, match="^ASC_INSTALL_SPIRE_BOOTSTRAP_PACKAGE_INVALID$"
    ):
        decode(bootstrap, imported["request"])


@pytest.mark.parametrize("step", ["agent-import", "agent-existing"])
def test_import_transport_never_mounts_server_operator_or_bootstrap_output(
    request: pytest.FixtureRequest,
    step: str,
) -> None:
    data: dict[str, Any] = request.getfixturevalue("transport")
    plan = Plan.model_validate(data["document"]["plan"])
    del data["engine"].volumes[plan.spire.project + "_installer"]
    data["docker"].volume("spire-control-bootstrap")
    data["engine"].volumes[plan.agent_project("control") + "_installer"] = (
        provider_volume(plan.agent_project("control"), "installer")
    )
    args = invoke(data, step)
    assert args[args.index("--project") + 1] == plan.agent_project("control")
    assert "authorize" not in args
    assert not any(plan.spire.project + "_" in arg for arg in args)
    if step == "agent-import":
        assert "--exported-bootstrap" in args
        assert any("target=/run/input,readonly" in arg for arg in args)
    else:
        assert "--exported-bootstrap" not in args and not any(
            "target=/run/input" in arg for arg in args
        )
