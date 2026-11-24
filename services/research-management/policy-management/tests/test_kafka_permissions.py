"""No broad admin or external-topic creation in the owner declaration."""

import pytest

from policy_management.kafka_permissions import arguments


def test_exact_legacy_read_and_owner_only_creation() -> None:
    values = arguments(
        "User:CN=pms-client", "User:CN=pms-topic-admin", "localizations", "translations"
    )
    created = [row for row in values if "Create" in row]
    assert len(created) == 6
    assert all(row[row.index("--topic") + 1].startswith("policy.") for row in created)
    legacy = next(row for row in values if "translation.results.v1" in row)
    assert legacy.count("Read") == legacy.count("Describe") == 1
    assert "Create" not in legacy and "Write" not in legacy
    assert all(
        "*" not in row and "Alter" not in row and "Delete" not in row for row in values
    )
    clusters = [row for row in values if "--cluster" in row]
    assert len(clusters) == 1 and clusters[0][-3:] == [
        "--operation",
        "IdempotentWrite",
        "--cluster",
    ]


@pytest.mark.parametrize(
    "client,admin,group",
    [
        ("User:*", "User:CN=admin", "one"),
        ("User:CN=client", "User:*", "one"),
        ("User:CN=client", "User:CN=admin", "*"),
    ],
)
def test_wildcard_binding_is_never_a_declaration(
    client: str, admin: str, group: str
) -> None:
    with pytest.raises(ValueError, match="EXACT_"):
        arguments(client, admin, group, "two")
