"""Owner topic declaration and deployment-boundary tests."""

from types import SimpleNamespace
from typing import Any

import pytest

from discovery_scope import topics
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


def test_legacy_subscription_topics_are_created_with_the_same_owner_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert set(topics.COMPATIBILITY_TOPICS) == {
        "discovery.scope-mode.v1",
        "discovery.user-domain-list-admissions.v1",
        "discovery.user-domain-list-revocations.v1",
    }
    names = set(topics.OWNED_TOPICS)
    expected = topic_profile(3, 1, 1, 1_048_576)
    created: list[str] = []

    class Future:
        def result(self, timeout: float) -> dict[str, SimpleNamespace]:
            assert timeout > 0
            return {
                key: SimpleNamespace(value=value) for key, value in expected.items()
            }

    class Admin:
        def list_topics(self, timeout: float) -> SimpleNamespace:
            return SimpleNamespace(
                topics={
                    name: SimpleNamespace(
                        error=None,
                        partitions={
                            index: SimpleNamespace(replicas=[1], leader=1, isrs=[1])
                            for index in range(3)
                        },
                    )
                    for name in names
                }
            )

        def create_topics(self, values: list[Any]) -> dict[str, Future]:
            for value in values:
                assert value.config == expected
                assert value.num_partitions == 3 and value.replication_factor == 1
                created.append(value.topic)
                names.add(value.topic)
            return {name: Future() for name in created}

        def describe_configs(self, resources: list[Any]) -> dict[Any, Future]:
            return {resource: Future() for resource in resources}

    def declaration(name: str, **settings: Any) -> SimpleNamespace:
        return SimpleNamespace(topic=name, **settings)

    monkeypatch.setattr(topics, "AdminClient", lambda _config: Admin())
    monkeypatch.setattr(topics, "NewTopic", declaration)
    monkeypatch.setattr(topics, "deployment_configuration", lambda: {})
    for key, value in {
        "PARTITIONS": "3",
        "REPLICATION_FACTOR": "1",
        "MIN_INSYNC_REPLICAS": "1",
        "MAX_MESSAGE_BYTES": "1048576",
    }.items():
        monkeypatch.setenv("AELEV_DSC_TOPIC_" + key, value)
    topics.run()
    assert set(created) == set(topics.COMPATIBILITY_TOPICS)
    assert names == set(topics.PROVISIONED_TOPICS)
