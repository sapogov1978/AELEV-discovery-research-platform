"""Owner topic declaration and deployment-boundary tests."""

import pytest

from deep_screening.topics import OWNED_TOPICS, deployment_configuration, topic_profile


def test_topic_profile_is_complete() -> None:
    assert set(OWNED_TOPICS) == {
        "discovery.sensor-surface-packages.v2",
        "discovery.sensor-surface-package-revocations.v2",
        "discovery.sensor-surface-packages.v3",
        "discovery.sensor-surface-package-revocations.v3",
        "discovery.sensor-surface-packages.v4",
        "discovery.sensor-surface-package-revocations.v4",
        "discovery.sensor-surface-packages.v5",
        "discovery.sensor-surface-package-revocations.v5",
    }
    assert topic_profile(3, 3, 2, 1_048_576) == {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": "1048576",
        "min.insync.replicas": "2",
    }


def test_plaintext_provisioning_is_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    monkeypatch.setenv("AELEV_DSS_KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
    monkeypatch.setenv("AELEV_DSS_ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="DSS_TOPIC_PROVISIONER_TLS_REQUIRED"):
        deployment_configuration()
