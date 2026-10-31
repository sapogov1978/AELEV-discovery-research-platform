"""Deployment-only local Kafka exception never downgrades remote environments."""

import os

import pytest

from advance_screening.kafka_topics import deployment_configuration


@pytest.fixture(autouse=True)
def topic_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("AELEV_ASC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AELEV_ASC_KAFKA_BOOTSTRAP_SERVERS", "broker:9092")


def test_explicit_local_plaintext_needs_no_dummy_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ASC_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    assert deployment_configuration() == {
        "bootstrap.servers": "broker:9092",
        "security.protocol": "PLAINTEXT",
        "client.id": "advance-screening-topic-provisioner",
    }


@pytest.mark.parametrize("environment", ["production", "test", "staging", "LOCAL", ""])
def test_nonlocal_plaintext_fails_closed(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", environment)
    monkeypatch.setenv("AELEV_ASC_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    with pytest.raises(RuntimeError, match="TLS_REQUIRED"):
        deployment_configuration()


@pytest.mark.parametrize("environment", ["local", "production"])
def test_ssl_requires_dedicated_deployment_identity(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", environment)
    monkeypatch.setenv("AELEV_ASC_KAFKA_SECURITY_PROTOCOL", "SSL")
    # A runtime identity is not an administrative-identity fallback.
    monkeypatch.setenv("AELEV_ASC_KAFKA_CA_FILE", "/runtime/ca.crt")
    with pytest.raises(RuntimeError, match="KAFKA_ADMIN_CA_FILE"):
        deployment_configuration()
    for name, value in {
        "CA_FILE": "/deployment/ca.crt",
        "CLIENT_CERT_FILE": "/deployment/client.crt",
        "CLIENT_KEY_FILE": "/deployment/client.key",
    }.items():
        monkeypatch.setenv("AELEV_ASC_KAFKA_ADMIN_" + name, value)
    result = deployment_configuration()
    assert result["ssl.endpoint.identification.algorithm"] == "https"
    assert result["ssl.ca.location"] == "/deployment/ca.crt"
    assert result["ssl.certificate.location"] == "/deployment/client.crt"
    assert result["ssl.key.location"] == "/deployment/client.key"


@pytest.mark.parametrize("protocol", ["SASL_PLAINTEXT", "ssl", "unexpected"])
def test_unknown_protocol_is_not_a_plaintext_fallback(
    monkeypatch: pytest.MonkeyPatch, protocol: str
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ASC_KAFKA_SECURITY_PROTOCOL", protocol)
    with pytest.raises(RuntimeError, match="PROTOCOL_INVALID"):
        deployment_configuration()


def test_protocol_must_be_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    with pytest.raises(RuntimeError, match="KAFKA_SECURITY_PROTOCOL"):
        deployment_configuration()
