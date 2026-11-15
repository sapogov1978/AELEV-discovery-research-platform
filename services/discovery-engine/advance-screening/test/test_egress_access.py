"""Read-only admission diagnostics cannot mask stale or expired operator state."""

import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

from advance_screening.egress_access import access_status, combined_status
from advance_screening.queue import Lease
from advance_screening.site_gateway import GatewayError, rejection_code
from advance_screening.worker import Worker


@pytest.mark.parametrize(
    "body,expected",
    [
        (b'{"code":"EGRESS_GRANT_EXPIRED"}', "EGRESS_GRANT_EXPIRED"),
        (b'{"code":"EGRESS_IDENTITY_BLOCKED"}', "EGRESS_IDENTITY_BLOCKED"),
        (b'{"code":"raw secret text"}', "ASC_GATEWAY_REJECTED"),
        (b"invalid", "ASC_GATEWAY_REJECTED"),
        (b"x" * 4097, "ASC_GATEWAY_REJECTED"),
    ],
)
def test_gateway_diagnostic_is_preserved_without_payload(
    body: bytes, expected: str
) -> None:
    assert rejection_code(body) == expected


@pytest.mark.parametrize(
    "code",
    [
        "EGRESS_GRANT_EXPIRED",
        "EGRESS_IDENTITY_BLOCKED",
        "ASC_GATEWAY_TLS_CERTIFICATE_EXPIRED",
    ],
)
def test_worker_journals_transport_code_instead_of_generic_inference_error(
    code: str,
) -> None:
    worker = cast(Worker, Mock(spec=Worker))
    screener = Mock()
    screener.classify.side_effect = GatewayError(code)
    worker.screener = cast(Any, screener)
    queue = Mock()
    worker.queue = queue
    lease = cast(Lease, Mock(context={}))
    assert Worker.execute(worker, lease) is False
    queue.fail.assert_called_once_with(lease, code)
    queue.complete.assert_not_called()


def test_gateway_error_never_persists_arbitrary_exception_text() -> None:
    assert str(GatewayError("password=not-a-code")) == "ASC_GATEWAY_REJECTED"


def test_report_preserves_last_failure_but_not_admin_paths(tmp_path: Path) -> None:
    source = tmp_path / "status.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "healthy": True,
                "code": "READY",
                "checked_at": 1000,
                "certificate_expires_at": 9000,
                "grant_expires_at": 9000,
                "ca_expires_at": 9000,
                "last_failure_code": "APPROVED_SCOPE_CHANGED",
                "last_failure_at": 500,
                "issuer": "/operator/private/path",
            }
        )
    )
    result = access_status(source, now=1010)
    assert result["healthy"] is True
    assert result["last_failure_code"] == "APPROVED_SCOPE_CHANGED"
    assert "issuer" not in result
    assert access_status(source, now=1200)["code"] == "RENEWAL_STATUS_STALE"
    assert access_status(source, now=999)["code"] == "RENEWAL_STATUS_STALE"


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"schema_version": 1, "checked_at": float("nan")},
        {"schema_version": 1, "code": "secret: raw text"},
    ],
)
def test_invalid_report_is_not_healthy(tmp_path: Path, value: object) -> None:
    source = tmp_path / "status.json"
    source.write_text(json.dumps(value))
    assert access_status(source, now=1000)["healthy"] is False


def test_missing_and_expired_report(tmp_path: Path) -> None:
    source = tmp_path / "status.json"
    assert access_status(source)["code"] == "RENEWAL_STATUS_UNAVAILABLE"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "healthy": True,
                "code": "READY",
                "checked_at": 1000,
                "certificate_expires_at": 999,
                "grant_expires_at": 9000,
                "ca_expires_at": 9000,
            }
        )
    )
    assert access_status(source, now=1000)["code"] == "ACCESS_EXPIRED"


def test_server_task_has_independent_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    now = time.time()
    client = {
        "schema_version": 1,
        "healthy": True,
        "code": "READY",
        "checked_at": now,
        "certificate_expires_at": now + 900000,
        "grant_expires_at": now + 900000,
        "ca_expires_at": now + 900000,
    }
    path = tmp_path / "status.json"
    path.write_text(json.dumps(client))
    monkeypatch.setenv("AELEV_ASC_EGRESS_STATUS_FILE", str(path))
    assert combined_status()["code"] == "SERVER_RENEWAL_UNHEALTHY"
    server = {k: v for k, v in client.items() if k != "grant_expires_at"}
    (tmp_path / "server-status.json").write_text(json.dumps(server))
    assert combined_status()["healthy"] is True
    server.update(checked_at=now - 1000, last_failure_code="PKI_COMMAND_FAILED")
    (tmp_path / "server-status.json").write_text(json.dumps(server))
    result = combined_status()
    assert result["healthy"] is False
    assert result["server"]["code"] == "RENEWAL_STATUS_STALE"
    assert result["server"]["last_failure_code"] == "PKI_COMMAND_FAILED"


def test_separate_server_report_refreshes_without_local_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    now = time.time()
    report = {
        "schema_version": 1,
        "healthy": True,
        "code": "READY",
        "checked_at": now,
        "certificate_expires_at": now + 900000,
        "grant_expires_at": now + 900000,
        "ca_expires_at": now + 900000,
    }
    client = tmp_path / "client"
    server = tmp_path / "server"
    client.mkdir()
    server.mkdir()
    (client / "status.json").write_text(json.dumps(report))
    # A valid legacy neighbor must not mask a missing explicit server report.
    (client / "server-status.json").write_text(json.dumps(report))
    target = server / "server-status.json"
    monkeypatch.setenv("AELEV_ASC_EGRESS_STATUS_FILE", str(client / "status.json"))
    monkeypatch.setenv("AELEV_ASC_EGRESS_SERVER_STATUS_FILE", str(target))
    assert combined_status()["code"] == "SERVER_RENEWAL_UNHEALTHY"
    server_report = {k: v for k, v in report.items() if k != "grant_expires_at"}
    target.write_text(json.dumps(server_report))
    assert combined_status()["healthy"] is True
    replacement = server / "replacement.json"
    replacement.write_text(json.dumps(server_report | {"checked_at": now - 1000}))
    replacement.replace(target)
    result = combined_status()
    assert result["healthy"] is False
    assert result["server"]["code"] == "RENEWAL_STATUS_STALE"
    target.unlink()
    assert combined_status()["server"]["code"] == "RENEWAL_STATUS_UNAVAILABLE"
