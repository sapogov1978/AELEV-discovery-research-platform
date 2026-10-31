"""Owner topic declaration and deployment-boundary tests."""

import pytest

from discovery_scope.topics import deployment_configuration, topic_profile


def test_topic_profile_is_complete() -> None:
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
    monkeypatch.setenv("AELEV_DSC_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    monkeypatch.setenv("AELEV_DSC_KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="DSC_TOPIC_PROVISIONER_TLS_REQUIRED"):
        deployment_configuration()
