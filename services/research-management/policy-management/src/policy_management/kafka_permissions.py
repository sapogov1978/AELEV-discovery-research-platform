"""Pure owner declarations as native kafka-acls.sh argument lists; no execution."""

from __future__ import annotations

import argparse
import json
import re

from .contracts import (
    LEGACY_LOCALIZATION_REQUEST_TOPIC,
    LEGACY_LOCALIZATION_RESULT_TOPIC,
    LEGACY_POLICY_PUBLISHED_TOPIC,
    LEGACY_TRANSLATION_RESULT_TOPIC,
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_RESULT_TOPIC,
    OWNED_TOPICS,
    POLICY_PUBLISHED_TOPIC,
    TRANSLATION_PRIORITY_TOPIC,
    TRANSLATION_RESULT_TOPIC,
)


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("PMS_KAFKA_EXACT_PRINCIPAL_REQUIRED")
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
    identity: str, topic_admin: str, localization_group: str, translation_group: str
) -> list[list[str]]:
    for group in (localization_group, translation_group):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", group):
            raise ValueError("PMS_KAFKA_EXACT_GROUP_REQUIRED")
    commands = [
        grant(topic_admin, "topic", topic, ("Create", "Describe", "DescribeConfigs"))
        for topic in OWNED_TOPICS
    ]
    for topic in (
        LOCALIZATION_REQUEST_TOPIC,
        LEGACY_LOCALIZATION_REQUEST_TOPIC,
        TRANSLATION_RESULT_TOPIC,
        LEGACY_TRANSLATION_RESULT_TOPIC,
    ):
        commands.append(grant(identity, "topic", topic, ("Read", "Describe")))
    for topic in (
        POLICY_PUBLISHED_TOPIC,
        LEGACY_POLICY_PUBLISHED_TOPIC,
        LOCALIZATION_RESULT_TOPIC,
        LEGACY_LOCALIZATION_RESULT_TOPIC,
        TRANSLATION_PRIORITY_TOPIC,
    ):
        commands.append(grant(identity, "topic", topic, ("Write", "Describe")))
    for group in sorted({localization_group, translation_group}):
        commands.append(grant(identity, "group", group, ("Read",)))
    # This enables the existing idempotent Producer, never topic/cluster admin.
    commands.append(grant(identity, "cluster", "", ("IdempotentWrite",)))
    return commands


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--topic-admin-principal", required=True)
    parser.add_argument("--localization-group", required=True)
    parser.add_argument("--translation-group", required=True)
    values = parser.parse_args()
    print(
        json.dumps(
            arguments(
                values.principal,
                values.topic_admin_principal,
                values.localization_group,
                values.translation_group,
            )
        )
    )


if __name__ == "__main__":
    main()
