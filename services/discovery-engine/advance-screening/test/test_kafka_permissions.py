"""Exact native ACL declarations derived from the normal owner runtime."""

import pytest

from advance_screening.kafka_permissions import arguments


@pytest.mark.parametrize(
    "identity,admin", [("User:*", "User:CN=admin"), ("User:CN=client", "User:*")]
)
def test_wildcard_principals_are_refused(identity: str, admin: str) -> None:
    with pytest.raises(ValueError, match="EXACT_PRINCIPAL"):
        arguments(identity, admin)


def test_only_exact_resources_and_existing_idempotent_producer_permission() -> None:
    rows = arguments("User:CN=client", "User:CN=admin")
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


def test_own_two_publications_are_the_only_topic_creation_scope() -> None:
    rows = arguments("User:CN=client", "User:CN=admin")
    creates = {row[row.index("--topic") + 1] for row in rows if "Create" in row}
    assert creates == {
        "discovery.advance-screening.site-accepted.v1",
        "discovery.advance-screening.site-acceptance-revoked.v1",
    }
    reads = {
        row[row.index("--topic") + 1]
        for row in rows
        if "Read" in row and "--topic" in row
    }
    assert "discovery.stage-commands.v1" in reads
    assert "discovery.domain-delegation-lifecycle.v1" in reads
    groups = {row[row.index("--group") + 1] for row in rows if "--group" in row}
    assert groups == {
        "aelev-advance-screening-intake-v1",
        "aelev-durable-delivery-advance-screening-v1",
    }
