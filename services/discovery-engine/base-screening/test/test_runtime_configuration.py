# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from base_screening.runtime import (
    _kafka_configuration,
    _required,
    _run_research_worker,
    _validate_api_identity,
    _validate_database_transport,
)


def test_research_slot_retries_storage_and_keeps_exact_worker_identity(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker = Mock()
    repository = Mock()
    repository.processes.run.side_effect = [
        OperationalError("private payload", {}, Exception("secret")),
        False,
    ]
    stop = Mock()
    stop.is_set.side_effect = [False, False, True]
    _run_research_worker(
        worker,
        repository=repository,
        role="triage",
        run_once=False,
        worker_id="slot-1",
        stop=stop,
    )
    assert stop.wait.call_args_list[0].args == (5.0,)
    assert stop.wait.call_args_list[1].args == (1.0,)
    repository.processes.run.assert_called_with(
        "triage", worker.run_once, worker_id="slot-1"
    )
    worker.close.assert_called_once()
    assert "secret" not in caplog.text
    assert "private payload" not in caplog.text


def test_research_once_propagates_storage_failure_and_closes_worker() -> None:
    worker = Mock()
    repository = Mock()
    repository.processes.run.side_effect = OperationalError("offline", {}, Exception())
    with pytest.raises(OperationalError):
        _run_research_worker(
            worker, repository=repository, role="triage", run_once=True
        )
    worker.close.assert_called_once()


def test_required_reads_secret_from_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("value-from-store\n", encoding="utf-8")
    monkeypatch.delenv("AELEV_BSS_TEST_SECRET", raising=False)
    monkeypatch.setenv("AELEV_BSS_TEST_SECRET_FILE", str(secret))

    assert _required("AELEV_BSS_TEST_SECRET") == "value-from-store"


def test_required_rejects_ambiguous_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("file-value", encoding="utf-8")
    monkeypatch.setenv("AELEV_BSS_TEST_SECRET", "direct-value")
    monkeypatch.setenv("AELEV_BSS_TEST_SECRET_FILE", str(secret))

    with pytest.raises(RuntimeError, match="set only one"):
        _required("AELEV_BSS_TEST_SECRET")


def test_production_database_requires_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="sslmode"):
        _validate_database_transport(
            "postgresql+psycopg://crawler:secret@postgres/crawler?sslmode=disable"
        )


def test_production_database_accepts_verified_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")

    _validate_database_transport(
        "postgresql+psycopg://crawler:secret@postgres/crawler?sslmode=verify-full"
    )


def test_production_kafka_requires_mtls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_BSS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_BSS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")

    with pytest.raises(RuntimeError, match="mTLS"):
        _kafka_configuration("test-client")


def test_production_kafka_builds_ssl_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_BSS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_BSS_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("AELEV_BSS_KAFKA_CA_PATH", "/identity/ca.pem")
    monkeypatch.setenv("AELEV_BSS_KAFKA_CLIENT_CERT_PATH", "/identity/tls.crt")
    monkeypatch.setenv("AELEV_BSS_KAFKA_CLIENT_KEY_PATH", "/identity/tls.key")

    configuration = _kafka_configuration("test-client")

    assert configuration["security.protocol"] == "SSL"
    assert configuration["ssl.key.location"] == "/identity/tls.key"


def test_production_kafka_admin_uses_separate_deployment_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_BSS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_BSS_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("AELEV_BSS_KAFKA_ADMIN_CA_PATH", "/admin/ca.pem")
    monkeypatch.setenv("AELEV_BSS_KAFKA_ADMIN_CLIENT_CERT_PATH", "/admin/tls.crt")
    monkeypatch.setenv("AELEV_BSS_KAFKA_ADMIN_CLIENT_KEY_PATH", "/admin/tls.key")

    configuration = _kafka_configuration("topic-provisioner", admin=True)

    assert configuration["ssl.ca.location"] == "/admin/ca.pem"
    assert configuration["ssl.certificate.location"] == "/admin/tls.crt"
    assert configuration["ssl.key.location"] == "/admin/tls.key"


def test_production_api_requires_https_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="HTTPS OIDC"):
        _validate_api_identity(
            "http://identity/realms/aelev",
            "",
            "base-screening",
            ("https://operator.example",),
        )


def test_production_api_accepts_https_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")

    _validate_api_identity(
        "https://identity.example/realms/aelev",
        "https://identity.example/realms/aelev/certs",
        "base-screening",
        ("https://operator.example",),
    )


def test_production_api_rejects_wildcard_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="operator UI origins"):
        _validate_api_identity(
            "https://identity.example/realms/aelev",
            "https://identity.example/realms/aelev/certs",
            "base-screening",
            ("https://*.example",),
        )
