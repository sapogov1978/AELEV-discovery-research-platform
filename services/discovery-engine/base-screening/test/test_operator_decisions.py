from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from postgres_fixture import isolated_database
from sqlalchemy import Connection, text

from base_screening.handoff_dispatch import dispatch_decision
from base_screening.repository import Repository, ResearchSnapshot, TriageResult

POLICY_REF = "sha256:" + "1" * 64
CONTENT_DIGEST = "sha256:" + "2" * 64


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


@pytest.fixture
def repository(database: Connection) -> Generator[Repository]:
    repo = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        yield repo
    finally:
        repo.close()


def _seed_screened_page(connection: Connection) -> None:
    connection.execute(
        text("""
            INSERT INTO domain_delegation (
                domain_name, zone_name, active, nameservers,
                first_revision_id, last_revision_id, last_operation
            ) VALUES (
                'example.com', 'com', true, ARRAY[]::text[],
                'seed', 'seed', 'ADDED'
            )
        """)
    )
    connection.execute(
        text("""
            UPDATE exploration_policy
            SET pms_policy_ref = :policy_ref,
                definition = CAST('{"name":"test"}' AS jsonb)
            WHERE policy_id = 'test' AND version = 1
        """),
        {"policy_ref": POLICY_REF},
    )
    connection.execute(
        text("""
            INSERT INTO frontier_item (
                frontier_id, url, domain_name, state, triage_observed_at
            ) VALUES (
                'page', 'https://example.com/', 'example.com', 'SKIP', now()
            )
        """)
    )
    connection.execute(
        text("""
            INSERT INTO frontier_provenance (
                provenance_id, frontier_id, origin_kind, evidence_ref, active
            ) VALUES (
                'provenance', 'page', 'ZONE_INGESTION_DOMAIN', 'seed', true
            )
        """)
    )
    connection.execute(
        text("""
            INSERT INTO frontier_feature_set (
                feature_set_id, frontier_id, extractor_version, content_digest,
                resolved_url, features, observed_at
            ) VALUES (
                'features', 'page', 'test-v1', :content_digest,
                'https://example.com/',
                CAST(:features AS jsonb), now()
            )
        """),
        {
            "content_digest": CONTENT_DIGEST,
            "features": (
                '{"handoff_request":{"schema_version":"4.0.0",'
                '"profile":{},"document":{"text":"saved page",'
                '"languages":["en"],"literal_signals":[]}}}'
            ),
        },
    )
    connection.execute(
        text("""
            INSERT INTO frontier_policy_decision (
                decision_id, feature_set_id, policy_id, version,
                state, reason_codes, semantic_evidence
            ) VALUES (
                'policy-decision', 'features', 'test', 1,
                'SKIP', ARRAY['POLICY_LITERAL_EXCLUSION'],
                CAST(:evidence AS jsonb)
            )
        """),
        {
            "evidence": (
                '{"document_url":"https://example.com/",'
                '"request":{"schema_version":"4.0.0",'
                '"profile":{},"document":{"text":"saved page",'
                '"languages":["en"],"literal_signals":[]}}}'
            )
        },
    )
    connection.execute(
        text("""
            INSERT INTO document_snapshot (
                snapshot_id, frontier_id, source_url, resolved_url,
                content_type, content_encoding, content_bytes, stored_bytes,
                content_digest, payload, observed_at
            ) VALUES (
                'snapshot', 'page', 'https://example.com/',
                'https://example.com/', 'text/html', 'gzip', 10, 10,
                :content_digest, CAST('saved page' AS bytea), now()
            )
        """),
        {"content_digest": CONTENT_DIGEST},
    )
    connection.commit()


def test_route_lists_separate_unprocessed_forwarded_and_not_forwarded_pages(
    database: Connection,
    repository: Repository,
) -> None:
    database.execute(
        text("""
            INSERT INTO frontier_item(frontier_id, url, domain_name, state)
            VALUES
                ('incoming', 'https://incoming.example/', 'incoming.example',
                 'DISCOVERED'),
                ('technical', 'https://technical.example/', 'technical.example',
                 'RECHECK'),
                ('skip-recheck', 'https://skip.example/', 'skip.example',
                 'RUNNING'),
                ('blocked', 'https://blocked.example/', 'blocked.example',
                 'BLOCKED')
        """)
    )
    database.execute(
        text("""
            INSERT INTO domain_delegation (
                domain_name, zone_name, active, nameservers,
                first_revision_id, last_revision_id, last_operation
            )
            SELECT domain_name, 'example', true, ARRAY[]::text[],
                   'seed', 'seed', 'ADDED'
            FROM frontier_item;
            INSERT INTO frontier_provenance (
                provenance_id, frontier_id, origin_kind, evidence_ref, active
            )
            SELECT frontier_id, frontier_id, 'ZONE_INGESTION_DOMAIN',
                   'seed', true
            FROM frontier_item
        """)
    )
    database.execute(
        text("""
            UPDATE frontier_item
            SET skip_recheck_stage = 'RECHECK30'
            WHERE frontier_id = 'skip-recheck'
        """)
    )
    database.commit()

    assert (
        repository.frontier_items_count(
            state=None,
            zone_name=None,
            domain_prefix=None,
            scope="incoming",
        )
        == 1
    )
    assert (
        repository.frontier_items_count(
            state=None,
            zone_name=None,
            domain_prefix=None,
            scope="forwarded",
        )
        == 0
    )
    assert (
        repository.frontier_items_count(
            state=None,
            zone_name=None,
            domain_prefix=None,
            scope="rejected",
        )
        == 3
    )
    assert {
        item["frontier_id"]
        for item in repository.frontier_items(
            state=None,
            zone_name=None,
            domain_prefix=None,
            limit=10,
            offset=0,
            scope="rejected",
        )
    } == {"technical", "skip-recheck", "blocked"}


def test_operator_can_accept_reject_and_accept_the_same_saved_page(
    database: Connection,
    repository: Repository,
) -> None:
    _seed_screened_page(database)
    progress_before = repository.overview()["triage_progress"]
    assert progress_before["completed_domains"] == 0
    assert progress_before["completed_last_hour"] == 0
    assert progress_before["completed_last_24_hours"] == 0
    processing = repository.overview()["processing_progress"]
    assert processing["completed_last_hour"] == processing["rejected_last_hour"] == 1

    repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key="accept-1",
        action="ACCEPT",
        rationale="",
    )
    repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key="accept-1",
        action="ACCEPT",
        rationale="",
    )
    forwarded = repository.frontier_items(
        state=None,
        zone_name=None,
        domain_prefix=None,
        limit=10,
        offset=0,
        scope="forwarded",
    )
    assert forwarded[0]["operator_decision"] == "ACCEPT"
    assert forwarded[0]["operator_decision_ready"] is True
    assert forwarded[0]["route"] == "FORWARDED"
    processing = repository.overview()["processing_progress"]
    assert processing["completed_last_hour"] == processing["forwarded_last_hour"] == 1
    assert processing["rejected_last_hour"] == 0

    repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key="reject-1",
        action="REJECT",
        rationale="wrong route",
    )
    rejected = repository.frontier_items(
        state=None,
        zone_name=None,
        domain_prefix=None,
        limit=10,
        offset=0,
        scope="rejected",
    )
    assert rejected[0]["operator_decision"] == "REJECT"
    assert rejected[0]["route"] == "REJECTED"
    processing = repository.overview()["processing_progress"]
    assert processing["completed_last_hour"] == processing["rejected_last_hour"] == 1
    assert processing["forwarded_last_hour"] == 0
    assert rejected[0]["skip_recheck_stage"] == "RECHECK10"
    assert "RECHECK10" in rejected[0]["state_explanation"]
    assert rejected[0]["route_explanation"] == "Страница не передана следующей стадии."

    repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key="accept-2",
        action="ACCEPT",
        rationale="restored",
    )
    progress_after = repository.overview()["triage_progress"]
    assert progress_after == progress_before

    with database.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT state FROM frontier_item WHERE frontier_id='page'")
            ).scalar_one()
            == "EXPLORE"
        )
        assert connection.execute(
            text(
                "SELECT array_agg(command_type ORDER BY recorded_at, command_id) "
                "FROM frontier_operator_command WHERE frontier_id='page'"
            )
        ).scalar_one() == ["ACCEPT", "REJECT", "ACCEPT"]
        assert connection.execute(
            text(
                "SELECT array_agg(generation ORDER BY generation) "
                "FROM cascade_dispatch WHERE frontier_id='page'"
            )
        ).scalar_one() == [1, 2]
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM outbox_event "
                    "WHERE state='PENDING' AND topic='discovery.stage-commands.v1'"
                )
            ).scalar_one()
            == 2
        )
        pending = connection.execute(
            text(
                "SELECT payload FROM outbox_event "
                "WHERE state='PENDING' AND topic='discovery.stage-commands.v1'"
            )
        ).scalars()
        assert {
            (body["data"]["action"], body["data"]["generation"])
            for raw in pending
            for body in [json.loads(bytes(raw))]
        } == {("CANCEL", 1), ("REQUEST", 2)}


def test_operator_can_reject_or_accept_before_page_material_is_saved(
    database: Connection,
    repository: Repository,
) -> None:
    database.execute(
        text("""
            INSERT INTO domain_delegation (
                domain_name, zone_name, active, nameservers,
                first_revision_id, last_revision_id, last_operation
            ) VALUES (
                'new.example', 'example', true, ARRAY[]::text[],
                'seed', 'seed', 'ADDED'
            );
            INSERT INTO frontier_item(frontier_id, url, domain_name, state)
            VALUES ('new', 'https://new.example/', 'new.example', 'DISCOVERED');
            INSERT INTO frontier_provenance(
                provenance_id, frontier_id, origin_kind, evidence_ref, active
            ) VALUES (
                'new-origin', 'new', 'ZONE_INGESTION_DOMAIN', 'seed', true
            )
        """)
    )
    database.commit()

    repository.record_operator_decision(
        "new",
        actor_id="operator",
        idempotency_key="reject-new",
        action="REJECT",
        rationale="",
    )
    assert database.execute(
        text(
            "SELECT state, skip_recheck_stage, "
            "next_attempt_at > now() + interval '9 days' "
            "FROM frontier_item WHERE frontier_id='new'"
        )
    ).one() == ("SKIP", "RECHECK10", True)

    repository.record_operator_decision(
        "new",
        actor_id="operator",
        idempotency_key="accept-new",
        action="ACCEPT",
        rationale="",
    )
    assert repository.overview()["triage_progress"]["completed_last_hour"] == 0
    assert database.execute(
        text(
            "SELECT state, last_reason_code FROM frontier_item WHERE frontier_id='new'"
        )
    ).one() == ("RECHECK", "OPERATOR_ACCEPT_PENDING_MATERIAL")
    assert database.execute(text("SELECT count(*) FROM outbox_event")).scalar_one() == 0

    items = repository.frontier_items(
        state=None,
        zone_name=None,
        domain_prefix="new.example",
        limit=10,
        offset=0,
        scope="rejected",
    )
    assert items[0]["operator_decision"] == "ACCEPT"
    assert items[0]["route"] == "REJECTED"
    assert items[0]["operator_accept_ready"] is True
    assert items[0]["operator_reject_ready"] is True

    database.execute(
        text(
            "UPDATE exploration_policy SET pms_policy_ref=:policy_ref "
            "WHERE policy_id='test' AND version=1"
        ),
        {"policy_ref": POLICY_REF},
    )
    database.commit()
    lease = repository.claim_frontier(worker_id="test", lease_seconds=30)
    assert lease is not None
    observed_at = datetime.now(UTC)
    repository.finish_triage(
        lease,
        worker_id="test",
        result=TriageResult(
            state="SKIP",
            policy_version=POLICY_REF,
            reason_codes=("POLICY_LITERAL_EXCLUSION",),
            resolved_url="https://new.example/",
            protocol="HTTPS",
            content_type="text/html",
            content_bytes=10,
            content_digest=CONTENT_DIGEST,
            latest_content_date=None,
            observed_at=observed_at,
            extracted_features={
                "extractor_version": "test-v1",
                "hostname_labels": ["new", "example"],
                "content_type": "text/html",
                "machine_readable": False,
                "truncated": False,
                "latest_content_date": None,
                "content_age_years": None,
                "last_change_interval_hours": None,
                "unchanged_for_days": None,
                "handoff_request": {
                    "schema_version": "4.0.0",
                    "profile": {},
                    "document": {
                        "text": "saved page",
                        "languages": ["en"],
                        "literal_signals": [],
                    },
                },
            },
            captured_snapshot=ResearchSnapshot(
                snapshot_id="snapshot-new",
                source_url="https://new.example/",
                resolved_url="https://new.example/",
                content_type="text/html",
                content_bytes=10,
                content_digest=CONTENT_DIGEST,
                compressed_payload=b"saved page",
                observed_at=observed_at,
            ),
        ),
        recheck_seconds=None,
    )
    progress = repository.overview()["triage_progress"]
    assert progress["completed_domains"] == 1
    assert progress["completed_last_hour"] == 1
    assert progress["completed_last_24_hours"] == 1
    assert database.execute(
        text(
            "SELECT state, last_reason_code FROM frontier_item WHERE frontier_id='new'"
        )
    ).one() == ("EXPLORE", "OPERATOR_ACCEPTED")
    forwarded = repository.frontier_items(
        state=None,
        zone_name=None,
        domain_prefix="new.example",
        limit=10,
        offset=0,
        scope="forwarded",
    )
    assert forwarded[0]["operator_decision"] == "ACCEPT"
    assert forwarded[0]["route"] == "FORWARDED"
    assert database.execute(
        text("SELECT policy_id, version FROM frontier_policy_decision")
    ).one() == ("test", 1)
    assert (
        database.execute(
            text("SELECT count(*) FROM outbox_event WHERE state='PENDING'")
        ).scalar_one()
        == 1
    )


def test_repeated_automatic_decision_keeps_one_pending_transfer(
    database: Connection,
    repository: Repository,
) -> None:
    _seed_screened_page(database)
    database.execute(
        text("""
            UPDATE frontier_policy_decision
            SET state = 'RECHECK', reason_codes = ARRAY['POLICY_NEXT_STAGE_PENDING']
            WHERE decision_id = 'policy-decision';
            INSERT INTO frontier_feature_set(
                feature_set_id, frontier_id, extractor_version, content_digest,
                resolved_url, features, observed_at
            )
            SELECT 'features-repeat', frontier_id, extractor_version,
                   content_digest, resolved_url, features, now()
            FROM frontier_feature_set WHERE feature_set_id = 'features';
            INSERT INTO frontier_policy_decision(
                decision_id, feature_set_id, policy_id, version,
                state, reason_codes, semantic_evidence
            )
            SELECT 'policy-decision-repeat', 'features-repeat', policy_id,
                   version, 'RECHECK', ARRAY['POLICY_NEXT_STAGE_PENDING'],
                   semantic_evidence
            FROM frontier_policy_decision
            WHERE decision_id = 'policy-decision'
        """)
    )
    dispatch_decision(database, "policy-decision")
    dispatch_decision(database, "policy-decision-repeat")
    database.commit()

    assert (
        database.execute(
            text("SELECT count(*) FROM cascade_dispatch WHERE frontier_id='page'")
        ).scalar_one()
        == 1
    )
    assert (
        database.execute(
            text("SELECT count(*) FROM outbox_event WHERE state='PENDING'")
        ).scalar_one()
        == 1
    )
    overview = repository.overview()
    assert overview["pending_outbox"] == 1
    assert overview["pending_transfers"] == 1
    assert overview["published_transfers"] == 0

    database.execute(
        text("""
            UPDATE outbox_event
            SET state = 'PUBLISHED', published_at = now()
            WHERE state = 'PENDING'
        """)
    )
    database.commit()

    published = repository.overview()
    assert published["pending_transfers"] == 0
    assert published["published_transfers"] == 1
