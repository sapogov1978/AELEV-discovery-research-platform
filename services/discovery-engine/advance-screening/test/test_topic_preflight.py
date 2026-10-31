"""Kafka preparation checks every existing topic before any side effect."""

from __future__ import annotations

import copy
import json
import os
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from confluent_kafka import Uuid

from advance_screening import kafka_topics as topics
from advance_screening.handoff import PUBLICATION_TOPICS


def future(value: Any) -> Future[Any]:
    result: Future[Any] = Future()
    result.set_result(value)
    return result


def fixture() -> Mock:
    admin = Mock()
    profile = topics.topic_profile(6, 1, 1, 1048576)
    partitions = {
        i: SimpleNamespace(replicas=[1], isrs=[1], leader=1, error=None)
        for i in range(6)
    }
    metadata = SimpleNamespace(
        cluster_id="local-cluster-id",
        topics={
            name: SimpleNamespace(error=None, partitions=copy.deepcopy(partitions))
            for name in PUBLICATION_TOPICS
        },
    )
    admin.list_topics.return_value = metadata

    def configs(resources: list[Any]) -> dict[Any, Future[Any]]:
        return {
            resource: future(
                {key: SimpleNamespace(value=value) for key, value in profile.items()}
            )
            for resource in resources
        }

    def descriptions(collection: Any, **_kwargs: Any) -> dict[str, Future[Any]]:
        assert collection.topic_names == sorted(PUBLICATION_TOPICS)
        return {
            name: future(
                SimpleNamespace(
                    name=name,
                    topic_id=Uuid(1, index),
                    is_internal=False,
                    partitions=list(partitions.values()),
                )
            )
            for index, name in enumerate(sorted(PUBLICATION_TOPICS), 1)
        }

    admin.describe_configs.side_effect = configs
    admin.describe_topics.side_effect = descriptions
    return admin


def verify(admin: Mock) -> dict[str, Any]:
    return topics.verify_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        min_insync_replicas=1,
        max_message_bytes=1048576,
        admin_factory=Mock(return_value=admin),
    )


def test_verify_reports_only_stable_owned_public_ids_without_mutation() -> None:
    admin = fixture()
    report = verify(admin)
    assert report["ready"] is True
    assert report["cluster_id"] == "local-cluster-id"
    assert set(report["topic_ids"]) == PUBLICATION_TOPICS
    assert admin.list_topics.call_count == admin.describe_topics.call_count == 2
    assert all(
        call.kwargs == {"timeout": 15} for call in admin.list_topics.call_args_list
    )
    admin.create_topics.assert_not_called()
    admin.alter_configs.assert_not_called()
    admin.delete_topics.assert_not_called()


@pytest.mark.parametrize("defect", ["config", "topology", "leader", "isr", "error"])
def test_bad_existing_topic_prevents_creation_of_other_missing_topic(
    defect: str,
) -> None:
    admin = fixture()
    first, last = sorted(PUBLICATION_TOPICS)
    metadata = admin.list_topics.return_value
    metadata.topics.pop(first)
    topic = metadata.topics[last]
    if defect == "config":

        def invalid_configs(resources: list[Any]) -> dict[Any, Future[Any]]:
            return {r: future({}) for r in resources}

        admin.describe_configs.side_effect = invalid_configs
    elif defect == "topology":
        topic.partitions.pop(0)
    elif defect == "leader":
        topic.partitions[0].leader = -1
    elif defect == "isr":
        topic.partitions[0].isrs = []
    else:
        topic.partitions[0].error = "partition-error"
    with pytest.raises(
        RuntimeError, match="ASC_TOPIC_(CONFIG|TOPOLOGY)_MISMATCH|ASC_TOPIC_NOT_READY"
    ):
        topics.provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            min_insync_replicas=1,
            max_message_bytes=1048576,
            admin_factory=Mock(return_value=admin),
        )
    admin.create_topics.assert_not_called()
    admin.alter_configs.assert_not_called()


def test_missing_topic_verification_never_uses_an_auto_creating_metadata_query() -> (
    None
):
    admin = fixture()
    admin.list_topics.return_value.topics.pop(sorted(PUBLICATION_TOPICS)[0])
    with pytest.raises(RuntimeError, match="TOPIC_UNAVAILABLE"):
        verify(admin)
    assert admin.list_topics.call_args.kwargs == {"timeout": 15}
    admin.create_topics.assert_not_called()
    admin.describe_topics.assert_not_called()


@pytest.mark.parametrize("cluster", [None, "", "bad\ncluster", "a" * 129])
def test_invalid_cluster_id_fails_before_topic_queries(cluster: object) -> None:
    admin = fixture()
    admin.list_topics.return_value.cluster_id = cluster
    with pytest.raises(RuntimeError, match="CLUSTER_ID_INVALID"):
        verify(admin)
    admin.describe_topics.assert_not_called()
    admin.create_topics.assert_not_called()


def test_unknown_create_ack_is_not_repeated_or_repaired_by_verification() -> None:
    admin = fixture()
    admin.list_topics.return_value.topics = {}

    def uncertain(items: list[Any]) -> dict[str, Future[Any]]:
        result: Future[Any] = Future()
        result.set_exception(TimeoutError("create acknowledgement unknown"))
        return {items[0].topic: result}

    admin.create_topics.side_effect = uncertain
    with pytest.raises(TimeoutError):
        topics.provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            min_insync_replicas=1,
            max_message_bytes=1048576,
            admin_factory=Mock(return_value=admin),
        )
    assert admin.create_topics.call_count == 1
    with pytest.raises(RuntimeError, match="TOPIC_UNAVAILABLE"):
        verify(admin)
    assert admin.create_topics.call_count == 1
    admin.alter_configs.assert_not_called()


def test_new_topic_waits_for_leader_and_isr_without_repeating_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = fixture()
    ready = admin.list_topics.return_value
    pending = copy.deepcopy(ready)
    for topic in pending.topics.values():
        topic.partitions[0].leader = -1
        topic.partitions[0].isrs = []
    admin.list_topics.side_effect = [SimpleNamespace(topics={}), pending, ready]

    def create(items: list[Any]) -> dict[str, Future[Any]]:
        return {item.topic: future(None) for item in items}

    admin.create_topics.side_effect = create
    sleeper = Mock()
    monkeypatch.setattr(topics.time, "sleep", sleeper)
    topics.provision_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        min_insync_replicas=1,
        max_message_bytes=1048576,
        admin_factory=Mock(return_value=admin),
    )
    assert admin.create_topics.call_count == 2
    assert admin.list_topics.call_count == 3
    sleeper.assert_called_once()


def test_read_only_entry_rejects_mutation_arguments_before_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from advance_screening.kafka_topics_check import main

    reader, writer = Mock(), Mock()
    monkeypatch.setattr(topics, "verify_owned_topics", reader)
    monkeypatch.setattr(topics, "provision_owned_topics", writer)
    monkeypatch.setattr("sys.argv", ["topics-check", "--provision"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    reader.assert_not_called()
    writer.assert_not_called()


@pytest.mark.parametrize(
    "defect", ["cluster", "topic-id", "internal", "name", "nil", "duplicate"]
)
def test_incoherent_or_invalid_identity_is_not_reported_as_ready(defect: str) -> None:
    admin = fixture()
    metadata = admin.list_topics.return_value
    if defect == "cluster":
        changed_metadata = copy.deepcopy(metadata)
        changed_metadata.cluster_id = "other-cluster-id"
        admin.list_topics.side_effect = [metadata, changed_metadata]
    else:
        original = admin.describe_topics.side_effect
        count = 0

        def changed_descriptions(
            collection: Any, **kwargs: Any
        ) -> dict[str, Future[Any]]:
            nonlocal count
            count += 1
            values: dict[str, Future[Any]] = original(collection, **kwargs)
            names = sorted(values)
            value = values[names[0]].result()
            if defect == "topic-id" and count == 2:
                value.topic_id = Uuid(3, 4)
            elif defect == "internal":
                value.is_internal = True
            elif defect == "name":
                value.name = "foreign-topic"
            elif defect == "nil":
                value.topic_id = "AAAAAAAAAAAAAAAAAAAAAA"
            elif defect == "duplicate":
                values[names[1]].result().topic_id = value.topic_id
            return values

        admin.describe_topics.side_effect = changed_descriptions
    with pytest.raises(RuntimeError, match="ASC_TOPIC_(IDENTITY|CLUSTER)_"):
        verify(admin)
    admin.create_topics.assert_not_called()
    admin.alter_configs.assert_not_called()


@pytest.mark.parametrize(
    "field",
    ["partitions", "replication_factor", "min_insync_replicas", "max_message_bytes"],
)
def test_boolean_profile_is_rejected_before_broker_connection(field: str) -> None:
    profile: dict[str, Any] = dict(
        partitions=6,
        replication_factor=1,
        min_insync_replicas=1,
        max_message_bytes=1048576,
    )
    profile[field] = True
    factory = Mock()
    with pytest.raises(ValueError, match="PROFILE_INVALID"):
        topics.verify_owned_topics({}, **profile, admin_factory=factory)
    factory.assert_not_called()


@pytest.mark.parametrize("dedicated", [False, True])
def test_verify_cli_uses_only_read_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dedicated: bool
) -> None:
    for name in list(os.environ):
        if name.startswith("AELEV_ASC_"):
            monkeypatch.delenv(name)
    for suffix, value in {
        "ENVIRONMENT": "local",
        "KAFKA_SECURITY_PROTOCOL": "PLAINTEXT",
        "KAFKA_BOOTSTRAP_SERVERS": "broker:9092",
        "KAFKA_TOPIC_PARTITIONS": "6",
        "KAFKA_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_TOPIC_MIN_INSYNC_REPLICAS": "1",
        "KAFKA_TOPIC_MAX_MESSAGE_BYTES": "1048576",
    }.items():
        monkeypatch.setenv("AELEV_ASC_" + suffix, value)
    result = {"ready": True}
    reader = Mock(return_value=result)
    writer = Mock(side_effect=AssertionError("must not mutate"))
    monkeypatch.setattr(topics, "verify_owned_topics", reader)
    monkeypatch.setattr(topics, "provision_owned_topics", writer)
    monkeypatch.setattr(
        "sys.argv", ["topics"] + ([] if dedicated else ["--verify-only"])
    )
    if dedicated:
        from advance_screening.kafka_topics_check import main

        main()
    else:
        topics.main()
    assert json.loads(capsys.readouterr().out) == result
    reader.assert_called_once()
    writer.assert_not_called()
