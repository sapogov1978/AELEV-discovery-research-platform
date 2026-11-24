"""Both contract versions use exact grants without a cluster administrator."""

import pytest

from discovery_scope.kafka_permissions import arguments
from discovery_scope.topics import PROVISIONED_TOPICS


def test_grants_are_exact_and_topic_admin_is_separate() -> None:
    rows = arguments("User:CN=scope-outbox", "User:CN=scope-topic-admin")
    creates = [row for row in rows if "Create" in row]
    assert {row[row.index("--topic") + 1] for row in creates} == set(PROVISIONED_TOPICS)
    assert all(
        row[row.index("--allow-principal") + 1] == "User:CN=scope-topic-admin"
        for row in creates
    )
    assert all(
        "*" not in row and "Alter" not in row and "Delete" not in row for row in rows
    )
    assert all(
        row[row.index("--resource-pattern-type") + 1] == "literal" for row in rows
    )


def test_external_wildcard_principal_is_refused() -> None:
    with pytest.raises(ValueError, match="EXACT_PRINCIPAL"):
        arguments("User:*", "User:CN=admin")
