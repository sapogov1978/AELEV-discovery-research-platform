from __future__ import annotations

import pytest

from zone_ingestion.egress import GatewayConnection


def test_local_gateway_also_requires_mtls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL", "http://egress:8080")

    with pytest.raises(RuntimeError, match="requires mutual TLS"):
        GatewayConnection.from_env(timeout_seconds=12.0)


def test_production_gateway_requires_https_and_mtls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL", "http://egress:8080")

    with pytest.raises(RuntimeError, match="requires mutual TLS"):
        GatewayConnection.from_env(timeout_seconds=12.0)


def test_production_gateway_accepts_complete_mtls_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL", "https://zone-egress:8080"
    )
    monkeypatch.setenv("AELEV_ZIS_EGRESS_GATEWAY_CA_PATH", "/identity/ca.pem")
    monkeypatch.setenv("AELEV_ZIS_EGRESS_CLIENT_CERT_PATH", "/identity/tls.crt")
    monkeypatch.setenv("AELEV_ZIS_EGRESS_CLIENT_KEY_PATH", "/identity/tls.key")

    connection = GatewayConnection.from_env(timeout_seconds=12.0)

    assert connection.url == "https://zone-egress:8080"
    assert connection.ca_path == "/identity/ca.pem"
    assert connection.client_cert_path == "/identity/tls.crt"
    assert connection.client_key_path == "/identity/tls.key"


def test_gateway_rejects_partial_client_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL", "https://egress:8080")
    monkeypatch.setenv("AELEV_ZIS_EGRESS_CLIENT_CERT_PATH", "/identity/tls.crt")

    with pytest.raises(RuntimeError, match="configuration is incomplete"):
        GatewayConnection.from_env(timeout_seconds=12.0)
