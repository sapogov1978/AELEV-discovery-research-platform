from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Never

import pytest

from policy_management import runtime


def test_migrator_rejects_plaintext_database_outside_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_upgrade(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("migration must remain fail closed")

    monkeypatch.setattr(sys, "argv", ["policy-management", "migrate"])
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_PMS_DATABASE_SSLMODE", "disable")
    monkeypatch.setattr(runtime.command, "upgrade", fail_upgrade)

    with pytest.raises(RuntimeError, match="PMS_DATABASE_TLS_REQUIRED"):
        runtime.main()


def test_database_requires_hostname_verification_outside_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_PMS_DATABASE_SSLMODE", "verify-ca")

    with pytest.raises(RuntimeError, match="PMS_DATABASE_TLS_REQUIRED"):
        runtime.ensure_database_transport()


def test_kafka_rejects_plaintext_outside_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_PMS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")

    with pytest.raises(RuntimeError, match="PMS_KAFKA_TLS_REQUIRED"):
        runtime.kafka_configuration("test")


def test_kafka_ssl_uses_only_the_selected_runtime_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ca = tmp_path / "runtime-ca"
    certificate = tmp_path / "runtime-cert"
    key = tmp_path / "runtime-key"
    for path in (ca, certificate, key):
        path.write_text("test", encoding="utf-8")
    key.chmod(0o600)
    values = {
        "AELEV_PMS_ENVIRONMENT": "production",
        "AELEV_PMS_KAFKA_SECURITY_PROTOCOL": "SSL",
        "AELEV_PMS_KAFKA_BOOTSTRAP_SERVERS": "kafka.example:9093",
        "AELEV_PMS_KAFKA_CA_FILE": str(ca),
        "AELEV_PMS_KAFKA_CLIENT_CERT_FILE": str(certificate),
        "AELEV_PMS_KAFKA_CLIENT_KEY_FILE": str(key),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    configuration = runtime.kafka_configuration("test")

    assert configuration["security.protocol"] == "SSL"
    assert configuration["ssl.ca.location"] == str(ca)
    assert configuration["ssl.certificate.location"] == str(certificate)
    assert configuration["ssl.key.location"] == str(key)
    assert all("admin" not in str(value) for value in configuration.values())


def test_oidc_rejects_http_outside_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_PMS_OIDC_ISSUER", "http://identity/realms/aelev")
    monkeypatch.setenv("AELEV_PMS_OIDC_JWKS_URL", "https://identity/jwks")

    with pytest.raises(RuntimeError, match="PMS_OIDC_HTTPS_REQUIRED"):
        runtime.ensure_oidc_transport()


def test_existing_topics_are_verified_without_recreation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = set(runtime.OWNED_TOPICS)
    assert names == {
        "policy.published.v4",
        "policy.localization-requests.v4",
        "policy.localization-results.v4",
        "policy.published.v3",
        "policy.localization-requests.v3",
        "policy.localization-results.v3",
    }
    expected = {
        "cleanup.policy": "delete",
        "retention.ms": "42",
        "retention.bytes": "84",
        "max.message.bytes": "1024",
        "min.insync.replicas": "1",
    }
    checked: set[str] = set()

    class Future:
        def result(self, timeout: float) -> dict[str, SimpleNamespace]:
            assert timeout > 0
            return {
                key: SimpleNamespace(value=value) for key, value in expected.items()
            }

    class Admin:
        def list_topics(self, timeout: float) -> SimpleNamespace:
            assert timeout > 0
            return SimpleNamespace(
                topics={
                    name: SimpleNamespace(partitions={0: SimpleNamespace(replicas=[1])})
                    for name in names
                }
            )

        def create_topics(self, _topics: list[object]) -> None:
            raise AssertionError("existing topics must not be recreated")

        def describe_configs(self, resources: list[Any]) -> dict[Any, Future]:
            checked.update(resource.name for resource in resources)
            return {resource: Future() for resource in resources}

    def admin_client(_configuration: dict[str, object]) -> Admin:
        return Admin()

    def configuration(_client_id: str, *, admin: bool = False) -> dict[str, object]:
        assert admin
        return {}

    monkeypatch.setattr(runtime, "AdminClient", admin_client)
    monkeypatch.setattr(runtime, "kafka_configuration", configuration)
    for name, value in {
        "AELEV_PMS_TOPIC_PARTITIONS": "1",
        "AELEV_PMS_TOPIC_REPLICATION_FACTOR": "1",
        "AELEV_PMS_TOPIC_RETENTION_MS": "42",
        "AELEV_PMS_TOPIC_RETENTION_BYTES": "84",
        "AELEV_PMS_TOPIC_MAX_MESSAGE_BYTES": "1024",
        "AELEV_PMS_TOPIC_MIN_INSYNC_REPLICAS": "1",
    }.items():
        monkeypatch.setenv(name, value)

    runtime.provision_topics()

    assert checked == names


def test_missing_legacy_topics_are_owned_and_created_without_external_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = {
        "policy.published.v4",
        "policy.localization-requests.v4",
        "policy.localization-results.v4",
    }
    expected = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": "1048576",
        "min.insync.replicas": "1",
    }
    created: list[str] = []

    class Future:
        def result(self, timeout: float) -> dict[str, SimpleNamespace]:
            return {
                key: SimpleNamespace(value=value) for key, value in expected.items()
            }

    class Admin:
        def list_topics(self, timeout: float) -> SimpleNamespace:
            return SimpleNamespace(
                topics={
                    name: SimpleNamespace(
                        partitions={
                            index: SimpleNamespace(replicas=[1]) for index in range(6)
                        }
                    )
                    for name in names
                }
            )

        def create_topics(self, values: list[Any]) -> dict[str, Future]:
            for value in values:
                assert value.config == expected
                assert value.num_partitions == 6 and value.replication_factor == 1
                created.append(value.topic)
                names.add(value.topic)
            return {name: Future() for name in created}

        def describe_configs(self, resources: list[Any]) -> dict[Any, Future]:
            return {resource: Future() for resource in resources}

    def declaration(name: str, **settings: Any) -> SimpleNamespace:
        return SimpleNamespace(topic=name, **settings)

    monkeypatch.setattr(runtime, "AdminClient", lambda _config: Admin())
    monkeypatch.setattr(runtime, "NewTopic", declaration)
    monkeypatch.setattr(runtime, "kafka_configuration", lambda _client, **_options: {})
    for key, value in {
        "PARTITIONS": "6",
        "REPLICATION_FACTOR": "1",
        "RETENTION_MS": "-1",
        "RETENTION_BYTES": "-1",
        "MIN_INSYNC_REPLICAS": "1",
        "MAX_MESSAGE_BYTES": "1048576",
    }.items():
        monkeypatch.setenv("AELEV_PMS_TOPIC_" + key, value)
    runtime.provision_topics()
    assert set(created) == {
        "policy.published.v3",
        "policy.localization-requests.v3",
        "policy.localization-results.v3",
    }
    assert all(not name.startswith("translation.") for name in created)
