"""Pure exact owner Kafka ACL declarations; the operator runs native CLI separately."""

from __future__ import annotations

import argparse
import json
import re

from aelev_delivery.journal import ACK_TOPIC, DELIVERY_TOPIC, REPLAY_TOPIC

from .events import COMMAND_TOPIC, LIFECYCLE_TOPIC
from .handoff import PUBLICATION_TOPICS

INTAKE_GROUP = "aelev-advance-screening-intake-v1"
DELIVERY_GROUP = "aelev-durable-delivery-advance-screening-v1"


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or not value[5:].strip()
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("ASC_KAFKA_EXACT_PRINCIPAL_REQUIRED")
    return value


def group_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", value):
        raise ValueError("ASC_KAFKA_EXACT_GROUP_REQUIRED")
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


def arguments(identity: str, topic_admin: str) -> list[list[str]]:
    commands = [
        grant(topic_admin, "topic", topic, ("Create", "Describe", "DescribeConfigs"))
        for topic in sorted(PUBLICATION_TOPICS)
    ]
    for topic in (COMMAND_TOPIC, LIFECYCLE_TOPIC):
        commands.append(grant(identity, "topic", topic, ("Read", "Describe")))
    for topic in sorted(PUBLICATION_TOPICS):
        commands.append(grant(identity, "topic", topic, ("Write", "Describe")))
    for topic in (DELIVERY_TOPIC, ACK_TOPIC, REPLAY_TOPIC):
        commands.append(grant(identity, "topic", topic, ("Read", "Write", "Describe")))
    for group in (INTAKE_GROUP, DELIVERY_GROUP):
        commands.append(grant(identity, "group", group, ("Read",)))
    commands.append(grant(identity, "cluster", "", ("IdempotentWrite",)))
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--topic-admin-principal", required=True)
    values = parser.parse_args()
    print(json.dumps(arguments(values.principal, values.topic_admin_principal)))


if __name__ == "__main__":
    main()
