"""Exact native ACL declarations derived from the normal owner runtime."""

import pytest

from base_screening.kafka_permissions import arguments


@pytest.mark.parametrize(
    "identity,admin", [("User:*", "User:CN=admin"), ("User:CN=client", "User:*")]
)
def test_wildcard_principals_are_refused(identity: str, admin: str) -> None:
    with pytest.raises(ValueError, match="EXACT_PRINCIPAL"):
        arguments(identity, admin, "configured-group")


def test_only_exact_resources_and_existing_idempotent_producer_permission() -> None:
    rows = arguments("User:CN=client", "User:CN=admin", "configured-group")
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


def test_policy_versions_and_shared_delivery_are_scoped_to_real_inputs() -> None:
    rows = arguments("User:CN=client", "User:CN=admin", "configured-group")
    reads = {
        row[row.index("--topic") + 1]
        for row in rows
        if "Read" in row and "--topic" in row
    }
    assert {
        "policy.published.v3",
        "policy.published.v4",
        "policy.localization-results.v3",
        "policy.localization-results.v4",
    } <= reads
    assert {
        "discovery.deliveries.v1",
        "discovery.delivery-acknowledgments.v1",
        "discovery.delivery-replay-requests.v1",
    } <= reads
    groups = {row[row.index("--group") + 1] for row in rows if "--group" in row}
    assert groups == {
        "configured-group",
        "aelev-base-screening-policy-projection-v4",
        "aelev-durable-delivery-base-screening-v1",
    }
    creates = {row[row.index("--topic") + 1] for row in rows if "Create" in row}
    assert creates == {
        "discovery.stage-commands.v1",
        "discovery.deliveries.v1",
        "discovery.delivery-acknowledgments.v1",
        "discovery.delivery-replay-requests.v1",
    }
    assert not any(topic.startswith("policy.") for topic in creates)
