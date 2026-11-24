"""Exact native ACL declarations derived from the normal owner runtime."""

import pytest

from zone_ingestion.kafka_permissions import arguments


@pytest.mark.parametrize(
    "identity,admin", [("User:*", "User:CN=admin"), ("User:CN=client", "User:*")]
)
def test_wildcard_principals_are_refused(identity: str, admin: str) -> None:
    with pytest.raises(ValueError, match="EXACT_PRINCIPAL"):
        arguments(identity, admin, "User:CN=reader", "configured-temp")


def test_only_exact_resources_and_existing_idempotent_producer_permission() -> None:
    rows = arguments(
        "User:CN=client", "User:CN=admin", "User:CN=reader", "configured-temp"
    )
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


def test_distinct_reader_cannot_write_or_create_and_external_input_is_not_owned() -> (
    None
):
    rows = arguments(
        "User:CN=client", "User:CN=admin", "User:CN=reader", "configured-temp"
    )
    reader = [
        row
        for row in rows
        if row[row.index("--allow-principal") + 1] == "User:CN=reader"
    ]
    assert len(reader) == 3
    assert all(
        "Read" in row
        and "DescribeConfigs" in row
        and "Write" not in row
        and "Create" not in row
        and "--cluster" not in row
        for row in reader
    )
    external = [row for row in rows if "discovery.temporary-zone-files.v1" in row]
    assert len(external) == 1 and "Read" in external[0] and "Create" not in external[0]
    groups = [row[row.index("--group") + 1] for row in rows if "--group" in row]
    assert groups == ["configured-temp"]
