"""The consumer exports existing rights through the provider, not its storage."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import pytest
from test_installation_identity_operator import fixture as identity_fixture
from test_installation_identity_operator import run
from test_installation_identity_transport import invoke, transport

REGISTERED_IDENTITY = identity_fixture
REGISTERED_TRANSPORT = transport


@pytest.mark.parametrize("failure", [None, "expired", "foreign", "revoked"])
def test_export_never_authorizes_or_starts_an_agent(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
) -> None:
    data: dict[str, Any] = request.getfixturevalue("identity_fixture")
    data["document"]["action"] = "export-bootstrap"
    data["configurations"]["sha256:" + "c" * 64]["Labels"] = {
        "io.aelev.spire.bootstrap-export": "1"
    }
    calls: list[str] = []

    def export(_plan: Any, *, role: str, action: str, **_kwargs: Any) -> bytes:
        calls.append(action)
        assert action == "export-bootstrap"
        if failure == "revoked":
            raise ValueError("ASC_INSTALL_SPIRE_OPERATOR_REVOKED")
        volume = data["docker"].resource_name("spire-" + role + "-request")
        original = json.loads(
            (data["engine"].root / volume / "request.json").read_bytes()
        )
        result = {
            "owner": "infrastructure-spire",
            "schema_version": 1,
            "phase": "EXPORTED",
            "operation_id": original["operation_id"],
            "node_id": original["node_id"],
            "resource_owner": "advance-screening",
            "request_digest": hashlib.sha256(
                json.dumps(original, sort_keys=True).encode()
            ).hexdigest(),
            "expires_at": time.time() + (-1 if failure == "expired" else 300),
            "export_volume": _plan.spire.project
            + "_bootstrap-export-"
            + original["operation_id"],
            "export_directory": "package",
        }
        if failure == "foreign":
            result["node_id"] = _plan.installation_id
        return json.dumps(result).encode()

    monkeypatch.setattr(data["docker"], "spire_task", export)
    if failure:
        with pytest.raises(ValueError, match="REVOKED|EXPORT_UNCONFIRMED"):
            run(data)
    else:
        report = run(data)
        assert report["code"] == "ASC_INSTALL_SPIRE_BOOTSTRAP_EXPORTED_NOT_DEPLOYED"
        assert not report["identity_ready"]
        assert not report["runtime_switched"] and not report["queue_resumed"]
    assert calls == ["export-bootstrap"]


def test_old_provider_image_is_rejected_before_export(
    request: pytest.FixtureRequest,
) -> None:
    data: dict[str, Any] = request.getfixturevalue("identity_fixture")
    data["document"]["action"] = "export-bootstrap"
    with pytest.raises(ValueError, match="IMAGE_UNCONFIRMED"):
        run(data)
    assert data["calls"] == []


def test_export_transport_mounts_no_canonical_server_or_token_state(
    request: pytest.FixtureRequest,
) -> None:
    data: dict[str, Any] = request.getfixturevalue("transport")
    args = invoke(data, "export-bootstrap")
    assert (
        args[args.index("--project") + 1]
        == data["document"]["plan"]["spire"]["project"]
    )
    assert args[args.index("-m") + 1 : args.index("-m") + 3] == [
        "aelev_spire.installation",
        "export-bootstrap",
    ]
    mounts = [args[i + 1] for i, value in enumerate(args) if value == "--mount"]
    assert len(mounts) == 3
    assert any("target=/run/input,readonly" in value for value in mounts)
    assert not any(
        "_operator," in value or "bootstrap-output" in value or "_server," in value
        for value in mounts
    )
