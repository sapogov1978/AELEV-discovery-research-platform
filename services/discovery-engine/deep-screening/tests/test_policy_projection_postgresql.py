"""Owner transactions on the existing explicitly disposable test_dss fixture."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from semantic_fixtures import accepted_event, publication
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import PolicyContextError, PolicyProjection
from deep_screening.storage import Repository


def test_projection_commit_replay_and_reactivation_preserve_first_snapshot(
    repository: Repository,
) -> None:
    projection = PolicyProjection(repository.engine)
    event = publication()
    raw = encode(event)
    policy_ref = event["data"]["policy_ref"]
    assert projection.ingest(raw, topic="policy.published.v4", partition=2, offset=9)
    original = projection.resolve(policy_ref)
    with repository.engine.connect() as connection:
        receipt = (
            connection.execute(
                text(
                    "SELECT topic,kafka_partition,kafka_offset,payload "
                    "FROM deep_policy_projection_inbox WHERE event_id=:event"
                ),
                {"event": event["id"]},
            )
            .mappings()
            .one()
        )
        assert (
            receipt["topic"],
            receipt["kafka_partition"],
            receipt["kafka_offset"],
        ) == ("policy.published.v4", 2, 9)
        assert bytes(receipt["payload"]) == raw
    assert not projection.ingest(
        raw, topic="policy.published.v4", partition=2, offset=10
    )
    event["id"] = "reactivated-event"
    event["data"]["publication_id"] = "reactivated-publication"
    assert projection.ingest(encode(event), topic="policy.published.v4", offset=11)
    assert projection.resolve(policy_ref) == original
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_policy_projection_inbox")
            ).scalar_one()
            == 2
        )


def test_event_collision_is_durable_and_blocks_both_contexts_without_rewrite(
    repository: Repository,
) -> None:
    projection = PolicyProjection(repository.engine)
    first = publication()
    assert projection.ingest(encode(first), topic="policy.published.v4")
    original = projection.resolve(first["data"]["policy_ref"])
    conflicting = publication()
    conflicting["data"]["description"] = "A different authentic-looking declaration."
    definition = {
        key: conflicting["data"][key]
        for key in (
            "title",
            "description",
            "source_language",
            "positive_terms",
            "negative_terms",
            "target_actions",
        )
    }
    different_ref = digest(encode(definition))
    conflicting["data"]["policy_ref"] = different_ref
    conflicting["subject"] = "policy/" + different_ref
    with pytest.raises(PolicyContextError, match="CONFLICT"):
        projection.ingest(encode(conflicting), topic="policy.published.v4")
    for policy_ref in (different_ref, first["data"]["policy_ref"]):
        with pytest.raises(PolicyContextError, match="CONFLICT"):
            projection.resolve(policy_ref)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT snapshot FROM deep_policy_context")
            ).scalar_one()
            == original
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_policy_projection_inbox")
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_policy_context_conflict")
            ).scalar_one()
            == 2
        )


def test_missing_user_list_digest_never_selects_an_available_policy(
    repository: Repository,
) -> None:
    projection = PolicyProjection(repository.engine)
    projection.ingest(encode(publication()), topic="policy.published.v4")
    with pytest.raises(PolicyContextError, match="MISSING_POLICY_CONTEXT"):
        projection.resolve(digest(b"a scope list, not a PMS policy"))


def test_required_subject_waits_without_claim_or_attempt_until_projection_commits(
    repository: Repository,
) -> None:
    event = publication()
    policy_ref = event["data"]["policy_ref"]
    assert repository.ingest(accepted_event(policy_ref))
    repository.command("worker", "RESUME", 0, "test", "Disposable owner regression")
    assert repository.claim("waiting-worker", require_subject=True) is None
    with repository.engine.connect() as connection:
        assert connection.execute(text("SELECT state,attempt FROM deep_job")).one() == (
            "PENDING",
            0,
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_submission")
            ).scalar_one()
            == 0
        )
    projection = PolicyProjection(repository.engine)
    assert projection.ingest(encode(event), topic="policy.published.v4", offset=7)
    lease = repository.claim("ready-worker", require_subject=True)
    assert lease is not None and lease.attempt == 1 and lease.policy_ref == policy_ref


def test_conflicted_subject_never_claims_even_with_a_retained_snapshot(
    repository: Repository,
) -> None:
    event = publication()
    policy_ref = event["data"]["policy_ref"]
    projection = PolicyProjection(repository.engine)
    assert projection.ingest(encode(event), topic="policy.published.v4")
    # A changed publication ID with the same immutable CloudEvent ID is a conflict.
    event["data"]["publication_id"] = "conflicting-publication"
    with pytest.raises(PolicyContextError, match="CONFLICT"):
        projection.ingest(encode(event), topic="policy.published.v4", offset=1)
    assert repository.ingest(accepted_event(policy_ref))
    repository.command("worker", "RESUME", 0, "test", "Disposable owner regression")
    assert repository.claim("blocked-worker", require_subject=True) is None
    with repository.engine.connect() as connection:
        assert connection.execute(text("SELECT state,attempt FROM deep_job")).one() == (
            "PENDING",
            0,
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_submission")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize(
    "table", ["deep_policy_context", "deep_policy_projection_inbox"]
)
def test_projection_history_cannot_be_deleted(
    repository: Repository, table: str
) -> None:
    projection = PolicyProjection(repository.engine)
    projection.ingest(encode(publication()), topic="policy.published.v4")
    with (
        pytest.raises(DBAPIError, match="POLICY_PROJECTION_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text(f"DELETE FROM {table}"))


def test_duplicate_consumer_delivery_commits_only_once(repository: Repository) -> None:
    projection = PolicyProjection(repository.engine)
    raw = encode(publication())

    def deliver(_value: int) -> bool:
        return projection.ingest(raw, topic="policy.published.v4")

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(deliver, range(2)))
    assert sorted(attempts) == [False, True]
