"""Exact native ACL declarations derived from the normal owner runtime."""

import pytest

from deep_screening.kafka_permissions import arguments


@pytest.mark.parametrize(
    "identity,admin", [("User:*", "User:CN=admin"), ("User:CN=client", "User:*")]
)
def test_wildcard_principals_are_refused(identity: str, admin: str) -> None:
    with pytest.raises(ValueError, match="EXACT_PRINCIPAL"):
        arguments(identity, admin, "configured-intake")


def test_only_exact_resources_and_existing_idempotent_producer_permission() -> None:
    rows = arguments("User:CN=client", "User:CN=admin", "configured-intake")
    assert all(
        "*" not in row and "Alter" not in row and "Delete" not in row for row in rows
    )
    assert all(
        row[row.index("--resource-pattern-type") + 1] == "literal" for row in rows
    )
    cluster = [row for row in rows if "--cluster" in row]
    assert len(cluster) == 1
    assert cluster[0][-3:] == ["--operation", "IdempotentWrite", "--cluster"]
    assert all(
        row[row.index("--allow-principal") + 1] == "User:CN=admin"
        for row in rows
        if "Create" in row
    )


def test_exact_scope_legacy_names_and_configured_group_are_read_only() -> None:
    rows = arguments("User:CN=client", "User:CN=admin", "configured-intake")
    reads = {
        row[row.index("--topic") + 1]
        for row in rows
        if "Read" in row and "--topic" in row
    }
    assert {
        "discovery.scope-mode.v1",
        "discovery.user-domain-list-admissions.v1",
        "discovery.user-domain-list-revocations.v1",
    } <= reads
    assert {"policy.published.v3", "policy.published.v4"} <= reads
    assert len(reads) == 10
    creates = {row[row.index("--topic") + 1] for row in rows if "Create" in row}
    assert len(creates) == 8 and all(
        "sensor-surface-package" in name for name in creates
    )
    assert not creates.intersection(reads)
    groups = [row[row.index("--group") + 1] for row in rows if "--group" in row]
    assert groups == ["configured-intake"]
