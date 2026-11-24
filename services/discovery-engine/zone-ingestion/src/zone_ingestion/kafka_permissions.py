"""Pure exact owner Kafka ACL declarations; the operator runs native CLI separately."""

from __future__ import annotations

import argparse
import json
import os
import re

from .kafka_topics import OWNED_TOPICS
from .temporary_zone_contract import TOPIC as TEMPORARY_ZONE_TOPIC


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or not value[5:].strip()
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("ZIS_KAFKA_EXACT_PRINCIPAL_REQUIRED")
    return value


def group_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", value):
        raise ValueError("ZIS_KAFKA_EXACT_GROUP_REQUIRED")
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


def arguments(
    identity: str, topic_admin: str, reader: str, consumer_group: str
) -> list[list[str]]:
    group_name(consumer_group)
    commands = [
        grant(topic_admin, "topic", topic, ("Create", "Describe", "DescribeConfigs"))
        for topic in OWNED_TOPICS
    ]
    for topic in OWNED_TOPICS:
        commands.append(grant(identity, "topic", topic, ("Write", "Describe")))
        commands.append(
            grant(reader, "topic", topic, ("Read", "Describe", "DescribeConfigs"))
        )
    # This existing external input is optional; ZIS never creates another owner's topic.
    commands.append(
        grant(identity, "topic", TEMPORARY_ZONE_TOPIC, ("Read", "Describe"))
    )
    commands.append(grant(identity, "group", consumer_group, ("Read",)))
    commands.append(grant(identity, "cluster", "", ("IdempotentWrite",)))
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--topic-admin-principal", required=True)
    parser.add_argument("--reader-principal", required=True)
    parser.add_argument(
        "--consumer-group",
        default=os.getenv(
            "AELEV_ZIS_TEMPORARY_ZONE_GROUP_ID",
            "aelev-zone-ingestion-temporary-zone-v1",
        ),
    )
    values = parser.parse_args()
    print(
        json.dumps(
            arguments(
                values.principal,
                values.topic_admin_principal,
                values.reader_principal,
                values.consumer_group,
            )
        )
    )


if __name__ == "__main__":
    main()
