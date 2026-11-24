"""Pure exact owner Kafka ACL declarations; the operator runs native CLI separately."""

from __future__ import annotations

import argparse
import json
import os
import re

from aelev_delivery.journal import ACK_TOPIC, DELIVERY_TOPIC, REPLAY_TOPIC

from .contracts import EXPECTED_TOPIC
from .kafka_topics import REQUIRED_TOPICS
from .policy_projection import (
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_REQUEST_TOPIC_V4,
    LOCALIZATION_RESULT_TOPIC,
    LOCALIZATION_RESULT_TOPIC_V4,
    PUBLISHED_TOPIC,
    PUBLISHED_TOPIC_V4,
)

LIFECYCLE_TOPIC = "discovery.domain-delegation-lifecycle.v1"
POLICY_GROUP = "aelev-base-screening-policy-projection-v4"
DELIVERY_GROUP = "aelev-durable-delivery-base-screening-v1"


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or not value[5:].strip()
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("BSS_KAFKA_EXACT_PRINCIPAL_REQUIRED")
    return value


def group_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", value):
        raise ValueError("BSS_KAFKA_EXACT_GROUP_REQUIRED")
    return value


def grant(
    identity: str, resource: str, name: str, operations: tuple[str, ...]
) -> list[str]:
    result = [
        "--add",
        "--allow-principal",
        principal(identity),
        "--resource-pattern-type",
        "literal",
    ]
    for operation in operations:
        result.extend(("--operation", operation))
    return result + ["--" + resource] + ([name] if name else [])


def arguments(identity: str, topic_admin: str, consumer_group: str) -> list[list[str]]:
    group_name(consumer_group)
    commands = [
        grant(topic_admin, "topic", topic, ("Create", "Describe", "DescribeConfigs"))
        for topic in REQUIRED_TOPICS
    ]
    shared = (DELIVERY_TOPIC, ACK_TOPIC, REPLAY_TOPIC)
    for topic in (
        EXPECTED_TOPIC,
        LIFECYCLE_TOPIC,
        PUBLISHED_TOPIC,
        PUBLISHED_TOPIC_V4,
        LOCALIZATION_RESULT_TOPIC,
        LOCALIZATION_RESULT_TOPIC_V4,
    ):
        commands.append(grant(identity, "topic", topic, ("Read", "Describe")))
    for topic in (
        "discovery.stage-commands.v1",
        LOCALIZATION_REQUEST_TOPIC,
        LOCALIZATION_REQUEST_TOPIC_V4,
    ):
        commands.append(grant(identity, "topic", topic, ("Write", "Describe")))
    for topic in shared:
        commands.append(grant(identity, "topic", topic, ("Read", "Write", "Describe")))
    for group in sorted({consumer_group, POLICY_GROUP, DELIVERY_GROUP}):
        commands.append(grant(identity, "group", group, ("Read",)))
    commands.append(grant(identity, "cluster", "", ("IdempotentWrite",)))
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--topic-admin-principal", required=True)
    parser.add_argument(
        "--consumer-group",
        default=os.getenv("AELEV_BSS_KAFKA_GROUP_ID", "aelev-web-discovery-crawler-v1"),
    )
    values = parser.parse_args()
    print(
        json.dumps(
            arguments(
                values.principal, values.topic_admin_principal, values.consumer_group
            )
        )
    )


if __name__ == "__main__":
    main()
