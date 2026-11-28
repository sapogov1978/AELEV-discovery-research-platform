"""Pure exact owner Kafka ACL declarations; the operator runs native CLI separately."""

from __future__ import annotations

import argparse
import json
import os
import re

from .contracts import (
    ACCEPTED_TOPIC,
    REVOKED_TOPIC,
    SCOPE_TOPIC,
    SCOPE_V2_TOPIC,
    USER_ADMITTED_TOPIC,
    USER_REVOKED_TOPIC,
    USER_TARGET_ADMITTED_TOPIC,
    USER_TARGET_REVOKED_TOPIC,
)
from .policy_projection import POLICY_TOPICS
from .topics import OWNED_TOPICS

INPUT_TOPICS = (
    ACCEPTED_TOPIC,
    REVOKED_TOPIC,
    SCOPE_TOPIC,
    SCOPE_V2_TOPIC,
    USER_ADMITTED_TOPIC,
    USER_REVOKED_TOPIC,
    USER_TARGET_ADMITTED_TOPIC,
    USER_TARGET_REVOKED_TOPIC,
    *POLICY_TOPICS,
)


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or not value[5:].strip()
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("DSS_KAFKA_EXACT_PRINCIPAL_REQUIRED")
    return value


def group_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", value):
        raise ValueError("DSS_KAFKA_EXACT_GROUP_REQUIRED")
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
        for topic in OWNED_TOPICS
    ]
    for topic in INPUT_TOPICS:
        commands.append(grant(identity, "topic", topic, ("Read", "Describe")))
    for topic in OWNED_TOPICS:
        commands.append(grant(identity, "topic", topic, ("Write", "Describe")))
    commands.append(grant(identity, "group", consumer_group, ("Read",)))
    commands.append(grant(identity, "cluster", "", ("IdempotentWrite",)))
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--topic-admin-principal", required=True)
    parser.add_argument(
        "--consumer-group",
        default=os.getenv("AELEV_DSS_KAFKA_CONSUMER_GROUP", "deep-screening-intake-v1"),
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
