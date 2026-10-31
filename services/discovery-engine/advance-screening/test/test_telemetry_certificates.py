"""Public telemetry renewal diagnostics must be fresh and bound to this owner."""

import json
from typing import Any

import pytest
from test_preview import client

from advance_screening import telemetry_certificates as owner


def report() -> dict[str, Any]:
    return {
        "owner": "telemetry-certificate-renewal",
        "consumer_owner": "advance-screening",
        "schema_version": 1,
        "healthy": True,
        "code": "TELEMETRY_RENEWAL_READY",
        "checked_at": 1000,
        "certificates": [
            {
                "id": "runtime",
                "healthy": True,
                "code": "TELEMETRY_RENEWAL_READY",
                "certificate_sha256": "a" * 64,
                "certificate_expires_at": 2000,
                "ca_expires_at": 3000,
            }
        ],
    }


def test_current_own_report_has_no_private_fields() -> None:
    value = report()
    value["issuer_key"] = "must-never-appear"
    result = owner.decode(json.dumps(value).encode(), "a" * 64, 1000)
    assert result["healthy"] and len(result["certificates"]) == 1
    assert "issuer_key" not in result


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner", "foreign"),
        ("consumer_owner", "foreign"),
        ("schema_version", True),
        ("healthy", 1),
        ("checked_at", True),
        ("checked_at", float("nan")),
        ("code", "sensitive/path"),
        ("certificates", []),
    ],
)
def test_malformed_or_foreign_report_is_not_healthy(field: str, value: Any) -> None:
    raw = report()
    raw[field] = value
    assert (
        owner.decode(json.dumps(raw).encode(), "a" * 64, 1000)["code"]
        == "TELEMETRY_RENEWAL_REPORT_INVALID"
    )


def test_stale_report_or_old_runtime_is_not_healthy() -> None:
    raw = json.dumps(report()).encode()
    assert owner.decode(raw, "a" * 64, 1181)["code"] == "TELEMETRY_RENEWAL_STATUS_STALE"
    assert (
        owner.decode(raw, "b" * 64, 1000)["code"]
        == "TELEMETRY_RENEWAL_MATERIAL_MISMATCH"
    )


def test_expired_entry_is_not_masked_by_healthy_operator() -> None:
    value = report()
    value["certificates"][0]["certificate_expires_at"] = 999
    assert not owner.decode(json.dumps(value).encode(), "a" * 64, 1000)["healthy"]


def test_report_requires_operator_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AELEV_ASC_TELEMETRY_RENEWAL_STATUS_FILE", raising=False)
    denied, _ = client(frozenset({"foreign.operator"}))
    headers = {"Authorization": "Bearer opaque"}
    assert denied.get("/telemetry-certificates").status_code == 401
    assert denied.get("/telemetry-certificates", headers=headers).status_code == 403
    allowed, repository = client(frozenset({"discovery.web.operator"}))
    assert allowed.get("/telemetry-certificates", headers=headers).status_code == 200
    repository.jobs.assert_not_called()
    repository.processing.assert_not_called()
