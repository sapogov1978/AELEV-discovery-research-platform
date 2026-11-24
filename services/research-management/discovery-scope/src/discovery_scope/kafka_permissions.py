"""Pure owner declarations as native kafka-acls.sh argument lists; no execution."""

from __future__ import annotations

import argparse
import json

from .topics import PROVISIONED_TOPICS


def principal(value: str) -> str:
    if (
        not value.startswith("User:")
        or not 6 <= len(value) <= 2048
        or "*" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("DSC_KAFKA_EXACT_PRINCIPAL_REQUIRED")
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
        for topic in PROVISIONED_TOPICS
    ]
    commands.extend(
        grant(identity, "topic", topic, ("Write", "Describe"))
        for topic in PROVISIONED_TOPICS
    )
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
