"""Public SQL-renewal diagnostics are bound, fresh, and fail closed."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_preview import client

from advance_screening import sql_certificate as owner

NOW = 1_800_000_000.0
LEAF = "a" * 64


def test_report_read_requires_existing_operator_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AELEV_ASC_SQL_RENEWAL_STATUS_FILE", raising=False)
    denied, _ = client(frozenset({"foreign.operator"}))
    headers = {"Authorization": "Bearer opaque"}
    assert denied.get("/database-certificate").status_code == 401
    assert denied.get("/database-certificate", headers=headers).status_code == 403
    allowed, repository = client(frozenset({"discovery.web.operator"}))
    response = allowed.get("/database-certificate", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"healthy": False, "code": "PG_RENEWAL_NOT_CONFIGURED"}
    repository.processing.assert_not_called()
    repository.jobs.assert_not_called()


def report() -> dict[str, Any]:
    return {
        "owner": "postgresql-client-renewal",
        "schema_version": 1,
        "healthy": True,
        "code": "PG_RENEWAL_READY",
        "checked_at": NOW,
        "certificate_sha256": LEAF,
        "certificate_expires_at": NOW + 90 * 86400,
        "ca_expires_at": NOW + 365 * 86400,
        "last_failure_code": None,
        "last_success_at": NOW,
        "last_verified_connection_at": NOW - 60,
    }


def decode(value: dict[str, Any]) -> dict[str, Any]:
    return owner.decode(
        json.dumps(value).encode(),
        leaf_sha256=LEAF,
        expires_at=NOW + 90 * 86400,
        ca_expires_at=NOW + 365 * 86400,
        now=NOW,
    )


def test_same_leaf_and_fresh_operator_report() -> None:
    value = report()
    value.update(
        issuer_key="private-material-must-never-appear", client_root="private-path"
    )
    result = decode(value)
    assert result["healthy"] and result["last_verified_connection_at"] == NOW - 60
    assert "issuer_key" not in result and "client_root" not in result


@pytest.mark.parametrize(
    "changes",
    [
        {"certificate_sha256": "b" * 64},
        {"certificate_expires_at": NOW + 1000},
        {"ca_expires_at": NOW + 1000},
    ],
)
def test_foreign_or_unpublished_material_is_not_healthy(
    changes: dict[str, Any],
) -> None:
    value = report()
    value.update(changes)
    result = decode(value)
    assert (
        not result["healthy"]
        and result["code"] == "PG_RENEWAL_REPORT_MATERIAL_MISMATCH"
    )


@pytest.mark.parametrize("checked", [NOW - 181, NOW + 1, None])
def test_stale_future_and_missing_heartbeat_are_not_healthy(
    checked: float | None,
) -> None:
    value = report()
    value["checked_at"] = checked
    assert decode(value)["code"] == "PG_RENEWAL_STATUS_STALE"


@pytest.mark.parametrize(
    "changes",
    [
        {"owner": "another-owner"},
        {"schema_version": True},
        {"healthy": 1},
        {"code": "private-path/should-not-leak"},
        {"code": None},
        {"checked_at": True},
        {"certificate_expires_at": float("nan")},
        {"ca_expires_at": float("inf")},
    ],
)
def test_malformed_report_rejected(changes: dict[str, Any]) -> None:
    value = report()
    value.update(changes)
    assert decode(value) == {"healthy": False, "code": "PG_RENEWAL_REPORT_INVALID"}


def test_duplicate_fields_rejected() -> None:
    content = json.dumps(report()).removesuffix("}") + ',"healthy":true}'
    result = owner.decode(
        content.encode(),
        leaf_sha256=LEAF,
        expires_at=NOW + 90 * 86400,
        ca_expires_at=NOW + 365 * 86400,
        now=NOW,
    )
    assert not result["healthy"] and result["code"] == "PG_RENEWAL_REPORT_INVALID"


def test_operator_error_preserved_with_healthy_process() -> None:
    value = report()
    value.update(healthy=False, code="PG_RENEWAL_SQL_AUTHORIZATION_FAILED")
    assert decode(value)["code"] == "PG_RENEWAL_SQL_AUTHORIZATION_FAILED"
    assert not decode(value)["healthy"]


def test_not_configured_emits_failure_gauge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AELEV_ASC_SQL_RENEWAL_STATUS_FILE", raising=False)
    text = owner.metrics()
    assert "aelev_asc_sql_certificate_renewal_healthy 0" in text
    assert 'code="PG_RENEWAL_NOT_CONFIGURED"' in text


def test_metric_names_and_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(owner, "status", lambda: decode(report()))
    text = owner.metrics()
    assert "aelev_asc_sql_certificate_renewal_healthy 1" in text
    assert "aelev_asc_sql_certificate_expires_at " in text
    assert "certificate_certificate" not in text
