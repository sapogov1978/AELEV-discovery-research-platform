"""Separate deployment task; runtime publication never has administrative keys."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from confluent_kafka import TopicCollection
from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

from .environment import getenv, require_setting
from .handoff import PUBLICATION_TOPICS


def topic_profile(
    partitions: int,
    replication_factor: int,
    min_insync_replicas: int,
    max_message_bytes: int,
) -> dict[str, str]:
    """One canonical publication profile shared by preparation and verification."""
    declaration = json.loads(
        (Path(__file__).resolve().parents[2] / "kafka" / "topics.json").read_bytes()
    )
    if declaration["owner"] != "advance-screening" or set(declaration["topics"]) != set(
        PUBLICATION_TOPICS
    ):
        raise ValueError("ASC_TOPIC_DECLARATION_INVALID")
    if (
        any(
            type(value) is not int
            for value in (
                partitions,
                replication_factor,
                min_insync_replicas,
                max_message_bytes,
            )
        )
        or partitions < 1
        or replication_factor < 1
        or not 1 <= min_insync_replicas <= replication_factor
        or max_message_bytes < 950_000
    ):
        raise ValueError("ASC_TOPIC_PROFILE_INVALID")
    expected = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "min.insync.replicas": str(min_insync_replicas),
        "max.message.bytes": str(max_message_bytes),
    }
    if any(
        expected.get(key) != value for key, value in declaration["config"].items()
    ) or set(declaration["config"]) != {
        "cleanup.policy",
        "retention.ms",
        "retention.bytes",
    }:
        raise ValueError("ASC_TOPIC_DECLARATION_INVALID")
    return expected


def topology_matches(topic: Any, partitions: int, replication_factor: int) -> bool:
    """Check public metadata only, without issuing another broker request."""
    return len(topic.partitions) == partitions and all(
        len(partition.replicas) == replication_factor
        for partition in topic.partitions.values()
    )


def partitions_ready(topic: Any, minimum_isr: int) -> bool:
    """Require usable leaders and the configured minimum in-sync replica set."""
    return all(
        partition.error is None
        and type(partition.leader) is int
        and partition.leader >= 0
        and len(partition.isrs) >= minimum_isr
        and set(partition.isrs) <= set(partition.replicas)
        for partition in topic.partitions.values()
    )


def check_topic(
    admin: Any,
    metadata: Any,
    name: str,
    *,
    partitions: int,
    replication_factor: int,
    expected: Mapping[str, str],
) -> None:
    """Validate one declared existing topic without issuing any mutation."""
    if name not in PUBLICATION_TOPICS:
        raise ValueError("ASC_TOPIC_DECLARATION_INVALID")
    topic = metadata.topics.get(name)
    if topic is None or topic.error is not None:
        raise RuntimeError("ASC_TOPIC_UNAVAILABLE:" + name)
    if not topology_matches(topic, partitions, replication_factor):
        raise RuntimeError("ASC_TOPIC_TOPOLOGY_MISMATCH:" + name)
    if not partitions_ready(topic, int(expected["min.insync.replicas"])):
        raise RuntimeError("ASC_TOPIC_NOT_READY:" + name)
    resource = ConfigResource(ConfigResource.Type.TOPIC, name)
    described = admin.describe_configs([resource])[resource].result(timeout=15)
    if any(
        key not in described or described[key].value != value
        for key, value in expected.items()
    ):
        raise RuntimeError("ASC_TOPIC_CONFIG_MISMATCH:" + name)


def topic_identities(
    admin: Any, partitions: int, replication_factor: int
) -> dict[str, str]:
    """Describe only known topic names through a non-creating Admin API."""
    descriptions = admin.describe_topics(
        TopicCollection(sorted(PUBLICATION_TOPICS)), request_timeout=15
    )
    identities: dict[str, str] = {}
    for name in sorted(PUBLICATION_TOPICS):
        description = descriptions[name].result(timeout=15)
        identifier = str(description.topic_id)
        if (
            description.name != name
            or description.is_internal is not False
            or re.fullmatch(r"[A-Za-z0-9_-]{22}", identifier) is None
            or identifier in {"0", "AAAAAAAAAAAAAAAAAAAAAA"}
            or len(description.partitions) != partitions
            or any(
                len(partition.replicas) != replication_factor
                for partition in description.partitions
            )
        ):
            raise RuntimeError("ASC_TOPIC_IDENTITY_INVALID")
        identities[name] = identifier
    if len(set(identities.values())) != len(PUBLICATION_TOPICS):
        raise RuntimeError("ASC_TOPIC_IDENTITY_INVALID")
    return identities


def verify_owned_topics(
    configuration: Mapping[str, object],
    *,
    partitions: int,
    replication_factor: int,
    min_insync_replicas: int,
    max_message_bytes: int,
    admin_factory: Callable[[dict[str, object]], Any] = AdminClient,
) -> dict[str, Any]:
    """Return bounded public broker/topic identities, never create or repair."""
    expected = topic_profile(
        partitions, replication_factor, min_insync_replicas, max_message_bytes
    )
    admin = admin_factory(dict(configuration))
    metadata = admin.list_topics(timeout=15)
    cluster = metadata.cluster_id
    if (
        not isinstance(cluster, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cluster) is None
    ):
        raise RuntimeError("ASC_TOPIC_CLUSTER_ID_INVALID")
    # DescribeTopics is a read-only Admin API; querying missing names through
    # list_topics(topic=...) could trigger broker auto-creation instead.
    for name in sorted(PUBLICATION_TOPICS):
        if name not in metadata.topics:
            raise RuntimeError("ASC_TOPIC_UNAVAILABLE:" + name)
    identities = topic_identities(admin, partitions, replication_factor)
    for snapshot in (metadata, admin.list_topics(timeout=15)):
        if snapshot.cluster_id != cluster:
            raise RuntimeError("ASC_TOPIC_CLUSTER_CHANGED")
        for name in sorted(PUBLICATION_TOPICS):
            check_topic(
                admin,
                snapshot,
                name,
                partitions=partitions,
                replication_factor=replication_factor,
                expected=expected,
            )
    if topic_identities(admin, partitions, replication_factor) != identities:
        raise RuntimeError("ASC_TOPIC_IDENTITY_CHANGED")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "cluster_id": cluster,
        "topic_ids": identities,
        "partitions": partitions,
        "replication_factor": replication_factor,
        "config": expected,
        "ready": True,
    }


def provision_owned_topics(
    configuration: Mapping[str, object],
    *,
    partitions: int,
    replication_factor: int,
    min_insync_replicas: int,
    max_message_bytes: int,
    admin_factory: Callable[[dict[str, object]], Any] = AdminClient,
) -> None:
    """Create only declared topics after checking every existing topic first."""
    expected = topic_profile(
        partitions, replication_factor, min_insync_replicas, max_message_bytes
    )
    admin = admin_factory(dict(configuration))
    metadata = admin.list_topics(timeout=15)
    for name in sorted(PUBLICATION_TOPICS):
        if name in metadata.topics:
            check_topic(
                admin,
                metadata,
                name,
                partitions=partitions,
                replication_factor=replication_factor,
                expected=expected,
            )
    for name in sorted(PUBLICATION_TOPICS):
        if name not in metadata.topics:
            admin.create_topics(
                [
                    NewTopic(
                        name,
                        num_partitions=partitions,
                        replication_factor=replication_factor,
                        config=expected,
                    )
                ]
            )[name].result(timeout=30)
    # CreateTopics acknowledgement precedes visibility in broker metadata.
    # Retry only reads; never repeat CreateTopics after an unknown result.
    deadline = time.monotonic() + 15
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("ASC_TOPIC_METADATA_NOT_READY")
        metadata = admin.list_topics(timeout=min(remaining, 2))
        if all(
            name in metadata.topics
            and metadata.topics[name].error is None
            and topology_matches(metadata.topics[name], partitions, replication_factor)
            and partitions_ready(metadata.topics[name], min_insync_replicas)
            for name in PUBLICATION_TOPICS
        ):
            break
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    for name in sorted(PUBLICATION_TOPICS):
        check_topic(
            admin,
            metadata,
            name,
            partitions=partitions,
            replication_factor=replication_factor,
            expected=expected,
        )


def deployment_configuration() -> dict[str, object]:
    """Keep mTLS mandatory except for the explicitly selected local broker."""
    protocol = require_setting("AELEV_ASC_KAFKA_SECURITY_PROTOCOL")
    if protocol not in {"PLAINTEXT", "SSL"}:
        raise RuntimeError("ASC_TOPIC_PROVISIONER_PROTOCOL_INVALID")
    if protocol == "PLAINTEXT" and getenv("AELEV_ASC_ENVIRONMENT") != "local":
        raise RuntimeError("ASC_TOPIC_PROVISIONER_TLS_REQUIRED")
    configuration: dict[str, object] = {
        "bootstrap.servers": require_setting("AELEV_ASC_KAFKA_BOOTSTRAP_SERVERS"),
        "security.protocol": protocol,
        "client.id": "advance-screening-topic-provisioner",
    }
    if protocol == "SSL":
        configuration.update(
            {
                "ssl.endpoint.identification.algorithm": "https",
                "ssl.ca.location": require_setting("AELEV_ASC_KAFKA_ADMIN_CA_FILE"),
                "ssl.certificate.location": require_setting(
                    "AELEV_ASC_KAFKA_ADMIN_CLIENT_CERT_FILE"
                ),
                "ssl.key.location": require_setting(
                    "AELEV_ASC_KAFKA_ADMIN_CLIENT_KEY_FILE"
                ),
            }
        )
    return configuration


def main(*, verify_only: bool = False) -> None:
    """Prepare owned topics without database access or runtime activation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    readonly = verify_only or args.verify_only
    action = verify_owned_topics if readonly else provision_owned_topics
    result = action(
        deployment_configuration(),
        partitions=int(require_setting("AELEV_ASC_KAFKA_TOPIC_PARTITIONS")),
        replication_factor=int(
            require_setting("AELEV_ASC_KAFKA_TOPIC_REPLICATION_FACTOR")
        ),
        min_insync_replicas=int(
            require_setting("AELEV_ASC_KAFKA_TOPIC_MIN_INSYNC_REPLICAS")
        ),
        max_message_bytes=int(
            require_setting("AELEV_ASC_KAFKA_TOPIC_MAX_MESSAGE_BYTES")
        ),
    )
    if readonly:
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
