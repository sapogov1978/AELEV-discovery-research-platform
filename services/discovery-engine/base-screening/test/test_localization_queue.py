# pyright: reportPrivateUsage=false
"""A missing policy translation holds the owner queue until a ready event."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Generator
from datetime import datetime
from pathlib import Path

import pytest
from postgres_fixture import isolated_database
from sqlalchemy import Connection, text
from test_operator_decisions import _seed_screened_page
from test_policy_projection import _definition, _event, _policy_ref, _published

from base_screening.handoff_dispatch import dispatch_decision
from base_screening.policy import ExplorationPolicy, semantic_profile_from_definition
from base_screening.policy_projection import (
    LOCALIZATION_RESULT_TOPIC_V4,
    PUBLISHED_TOPIC_V4,
    accept_localization_provided,
    accept_policy_published,
    translation_units,
)
from base_screening.repository import Repository
from base_screening.triage import DomainTriager, Snapshot


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


@pytest.fixture
def waiting(
    database: Connection,
) -> Generator[tuple[Repository, ExplorationPolicy, dict[str, object]]]:
    _seed_screened_page(database)
    definition = _definition()
    reference = _policy_ref(definition)
    accept_policy_published(
        database.engine,
        _published(definition, reference),
        topic=PUBLISHED_TOPIC_V4,
        partition=0,
        offset=1,
    )
    repository = Repository(
        database.engine.url.render_as_string(hide_password=False),
        handoff_enabled=True,
        policy_management_required=True,
    )
    policy = repository.active_exploration_policy()
    profile = semantic_profile_from_definition(policy.definition)
    assert profile is not None
    request = {
        "schema_version": "4.0.0",
        "profile": profile.as_dict(),
        "document": {
            "text": "Eine öffentliche Forschungsseite mit veröffentlichten Daten.",
            "languages": ["de"],
            "literal_signals": [],
        },
    }
    features = {
        "localization_status": "PENDING",
        "subject_cascade_status": "LOCALIZATION_PENDING",
        "detected_languages": ["de"],
        "declared_languages": ["de"],
        "handoff_request": request,
    }
    database.execute(
        text("""
            UPDATE frontier_item SET state='RECHECK', next_attempt_at=NULL,
                last_reason_code='POLICY_LOCALIZATION_PENDING'
            WHERE frontier_id='page'
        """)
    )
    database.execute(
        text("""
            UPDATE frontier_feature_set SET features=CAST(:features AS jsonb)
            WHERE feature_set_id='features'
        """),
        {"features": json.dumps(features)},
    )
    database.execute(
        text("""
            UPDATE frontier_policy_decision
            SET policy_id=:policy_id, version=:version, state='RECHECK',
                reason_codes=ARRAY['POLICY_LOCALIZATION_PENDING'],
                semantic_evidence=CAST(:evidence AS jsonb)
            WHERE decision_id='policy-decision'
        """),
        {
            "policy_id": policy.policy_id,
            "version": policy.version,
            "evidence": json.dumps(
                {
                    "status": "DEFERRED",
                    "request": request,
                    "document_url": "https://example.com/",
                }
            ),
        },
    )
    database.commit()
    assert repository.localized_subject_profile(policy, "de")["state"] == "PENDING"
    try:
        yield repository, policy, definition
    finally:
        repository.close()


def _requests(connection: Connection) -> int:
    return int(
        connection.execute(
            text("""
        SELECT count(*) FROM outbox_event
        WHERE topic='discovery.stage-commands.v1'
          AND convert_from(payload,'UTF8')::jsonb #>> '{data,action}'='REQUEST'
    """)
        ).scalar_one()
    )


def _ready_event(
    connection: Connection, definition: dict[str, object], policy: ExplorationPolicy
) -> bytes:
    request = json.loads(
        bytes(
            connection.execute(
                text("""
        SELECT payload FROM outbox_event
        WHERE topic='policy.localization-requests.v4'
    """)
            ).scalar_one()
        )
    )
    _, _, source_lines = translation_units(definition)
    lines = ["de:" + line for line in source_lines]
    return _event(
        "PolicyLocalizationProvidedV4",
        "com.aelev.policy-localization-provided.v4",
        {
            "request_id": request["data"]["request_id"],
            "policy_ref": policy.pms_policy_ref,
            "source_language": "en",
            "target_language": "de",
            "status": "READY",
            "title": lines[0],
            "description": lines[1],
            "positive_terms": lines[2:4],
            "negative_terms": lines[4:6],
            "target_actions": lines[6:],
            "localization_ref": "sha256:"
            + hashlib.sha256(
                json.dumps(
                    {
                        "policy_ref": policy.pms_policy_ref,
                        "target_language": "de",
                        "lines": lines,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
            "error_code": "",
        },
    )


@pytest.mark.parametrize(
    "state", ["PENDING", "PARTIAL", "FAILED", "RUNNING", None, "NOT_REQUIRED"]
)
def test_unready_or_missing_localization_cannot_dispatch(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
    state: str | None,
) -> None:
    del waiting
    database.execute(
        text("""
        UPDATE frontier_feature_set SET features =
            CASE WHEN CAST(:state AS text) IS NULL
                THEN features - 'localization_status'
                ELSE jsonb_set(features, '{localization_status}',
                               to_jsonb(CAST(:state AS text))) END
    """),
        {"state": state},
    )
    database.execute(
        text("""
        UPDATE frontier_policy_decision
        SET reason_codes=ARRAY['POLICY_NEXT_STAGE_PENDING']
    """)
    )
    dispatch_decision(database, "policy-decision")
    assert (
        database.execute(text("SELECT count(*) FROM cascade_dispatch")).scalar_one()
        == 0
    )
    assert _requests(database) == 0


def test_operator_accept_preserves_intent_without_bypassing_localization(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
) -> None:
    repository, _, _ = waiting
    result = repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key="wait-for-policy",
        action="ACCEPT",
        rationale="Preserve selection until policy is available",
    )
    assert result["state"] == "RECHECK"
    assert result["route"] == "INCOMING"
    assert result["last_reason_code"] == "POLICY_LOCALIZATION_PENDING"
    assert result["next_attempt_at"] is None
    assert _requests(database) == 0
    assert (
        database.execute(
            text("SELECT count(*) FROM frontier_operator_command")
        ).scalar_one()
        == 1
    )


class _Fetcher:
    def __init__(self, *, parked: bool = False, broker_sale: bool = False) -> None:
        self.parked = parked
        self.broker_sale = broker_sale

    def fetch(self, root_url: str) -> Snapshot:
        body = (
            '<html lang="de"><body><h1>Öffentliche Forschungsdaten</h1>'
            + "Diese Seite veröffentlicht wissenschaftliche Daten und Informationen. "
            * 8
            + "</body></html>"
        )
        if self.parked:
            body += (
                '<script>window.LANDER_SYSTEM="PW";</script>'
                '<script>_trfd.push({ap:"parking"});</script>'
                '<img src="https://img1.wsimg.com/parking-lander/example.svg">'
            )
        if self.broker_sale:
            sale = (
                Path(__file__).parent
                / "fixtures/page-disposition/inline-domain-sale.html"
            ).read_text(encoding="utf-8")
            # Retain the sale structure for the seeded target and use German
            # prose so this case exercises the missing German policy projection.
            sale = sale.replace("ExampleName", "Example").replace(
                "Example<wbr>Name", "Exam<wbr>ple"
            )
            sale = sale.replace(".test", ".com").replace('lang="en"', 'lang="de"')
            sale = sale.replace(
                "Get Example.com — Domain sale listing", "Domainangebot Example.com"
            ).replace(
                "Why Example.com is worth owning", "Informationen zum Domainangebot"
            )
            prose = (
                "<p>"
                + (
                    "Diese Seite veröffentlicht wissenschaftliche "
                    "Daten und Informationen. "
                )
                * 8
                + "</p>"
            )
            body = sale.replace("<body>", "<body>" + prose)
        return Snapshot(
            body.encode(), "text/html", root_url, False, declared_charset="utf-8"
        )


def test_ready_event_releases_waiter_only_for_a_new_base_check(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
) -> None:
    repository, policy, definition = waiting
    database.execute(text("UPDATE frontier_item SET state='DISCOVERED'"))
    database.commit()

    def history(_frontier: str, _digest: str, _at: datetime) -> dict[str, int | None]:
        return {"last_change_interval_hours": None, "unchanged_for_days": None}

    triager = DomainTriager(
        _Fetcher(),
        lambda: policy,
        history,
        localization_provider=repository.localized_subject_profile,
    )
    lease = repository.claim_frontier(worker_id="test-worker", lease_seconds=60)
    assert lease is not None
    result = triager.triage(lease)
    assert result.reason_codes == ("POLICY_LOCALIZATION_PENDING",)
    repository.finish_triage(
        lease, worker_id="test-worker", result=result, recheck_seconds=3600
    )
    held = repository.frontier_details("page")
    assert held["state"] == "RECHECK" and held["next_attempt_at"] is None
    assert held["route"] == "INCOMING"
    assert repository.overview()["queue"]["depth"] == 1
    assert repository.overview()["processing_progress"]["completed_last_hour"] == 0
    assert repository.claim_frontier(worker_id="test-worker", lease_seconds=60) is None
    assert _requests(database) == 0
    reopened = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        assert reopened.frontier_details("page")["route"] == "INCOMING"
    finally:
        reopened.close()
    provided = _ready_event(database, definition, policy)
    accept_localization_provided(
        database.engine,
        provided,
        topic=LOCALIZATION_RESULT_TOPIC_V4,
        partition=0,
        offset=2,
    )
    accept_localization_provided(
        database.engine,
        provided,
        topic=LOCALIZATION_RESULT_TOPIC_V4,
        partition=0,
        offset=2,
    )
    released = repository.frontier_details("page")
    assert released["state"] == "RETRY_SCHEDULED"
    assert released["last_reason_code"] == "POLICY_LOCALIZATION_READY"
    assert _requests(database) == 0
    lease = repository.claim_frontier(worker_id="test-worker", lease_seconds=60)
    assert lease is not None
    result = triager.triage(lease)
    assert result.extracted_features["localization_status"] == "READY"
    repository.finish_triage(
        lease, worker_id="test-worker", result=result, recheck_seconds=3600
    )
    assert _requests(database) == 1
    assert repository.frontier_details("page")["route"] == "FORWARDED"
    assert (
        database.execute(
            text("SELECT desired_state FROM process_control WHERE role='triage'")
        ).scalar_one()
        == "PAUSED"
    )


@pytest.mark.parametrize("broker_sale", [False, True], ids=["registrar", "broker"])
def test_technical_rejection_also_waits_for_the_required_policy_translation(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
    broker_sale: bool,
) -> None:
    repository, policy, definition = waiting
    database.execute(text("UPDATE frontier_item SET state='DISCOVERED'"))
    database.commit()
    triager = DomainTriager(
        _Fetcher(parked=not broker_sale, broker_sale=broker_sale),
        lambda: policy,
        repository.content_change_features,
        localization_provider=repository.localized_subject_profile,
    )
    lease = repository.claim_frontier(worker_id="test-worker", lease_seconds=60)
    assert lease is not None
    result = triager.triage(lease)
    assert result.extracted_features["page_disposition"] == "PARKED_CONFIRMED"
    if broker_sale:
        assert result.extracted_features["page_disposition_evidence"] == [
            "DOMAIN_SALE_TARGET_HEADING",
            "DOMAIN_SALE_BADGE",
            "DOMAIN_TARGET_PURCHASE_ACTION",
        ]
    assert result.state == "RECHECK"
    assert result.reason_codes == ("POLICY_LOCALIZATION_PENDING",)
    repository.finish_triage(
        lease, worker_id="test-worker", result=result, recheck_seconds=3600
    )
    assert repository.frontier_details("page")["route"] == "INCOMING"
    assert _requests(database) == 0
    accept_localization_provided(
        database.engine,
        _ready_event(database, definition, policy),
        topic=LOCALIZATION_RESULT_TOPIC_V4,
        partition=0,
        offset=2,
    )
    lease = repository.claim_frontier(worker_id="test-worker", lease_seconds=60)
    assert lease is not None
    result = triager.triage(lease)
    assert result.state == "SKIP"
    assert result.reason_codes == ("TECHNICAL_PARKING_CONFIRMED",)
    repository.finish_triage(
        lease, worker_id="test-worker", result=result, recheck_seconds=None
    )
    assert repository.frontier_details("page")["route"] == "REJECTED"
    assert _requests(database) == 0
    assert (
        database.execute(
            text("SELECT desired_state FROM process_control WHERE role='triage'")
        ).scalar_one()
        == "PAUSED"
    )


def test_ready_before_triage_commit_does_not_strand_the_waiter(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
) -> None:
    repository, policy, definition = waiting
    database.execute(text("UPDATE frontier_item SET state='DISCOVERED'"))
    database.commit()
    triager = DomainTriager(
        _Fetcher(),
        lambda: policy,
        repository.content_change_features,
        localization_provider=repository.localized_subject_profile,
    )
    lease = repository.claim_frontier(worker_id="test-worker", lease_seconds=60)
    assert lease is not None
    result = triager.triage(lease)
    assert result.reason_codes == ("POLICY_LOCALIZATION_PENDING",)
    accept_localization_provided(
        database.engine,
        _ready_event(database, definition, policy),
        topic=LOCALIZATION_RESULT_TOPIC_V4,
        partition=0,
        offset=2,
    )
    repository.finish_triage(
        lease, worker_id="test-worker", result=result, recheck_seconds=3600
    )
    released = repository.frontier_details("page")
    assert released["state"] == "RETRY_SCHEDULED"
    assert released["last_reason_code"] == "POLICY_LOCALIZATION_READY"
    assert released["route"] == "INCOMING"
    assert _requests(database) == 0


def test_ready_event_preserves_manual_rejection(
    database: Connection,
    waiting: tuple[Repository, ExplorationPolicy, dict[str, object]],
) -> None:
    repository, policy, definition = waiting
    repository.record_operator_decision(
        "page",
        actor_id="operator",
        idempotency_key=str(uuid.uuid4()),
        action="REJECT",
        rationale="Explicit operator rejection",
    )
    provided = _ready_event(database, definition, policy)
    accept_localization_provided(
        database.engine,
        provided,
        topic=LOCALIZATION_RESULT_TOPIC_V4,
        partition=0,
        offset=2,
    )
    result = repository.frontier_details("page")
    assert result["state"] == "SKIP"
    assert result["last_reason_code"] == "OPERATOR_REJECTED"
    assert result["route"] == "REJECTED"
    assert _requests(database) == 0
