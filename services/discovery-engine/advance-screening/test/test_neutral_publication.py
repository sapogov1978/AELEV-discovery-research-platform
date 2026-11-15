"""Neutral site contracts, no recipient debt, and immutable legacy compatibility."""

import copy
import json
from unittest.mock import Mock

import pytest
from aelev_contracts.validation import validate_event
from confluent_kafka.admin import ConfigResource, NewTopic
from fastapi.testclient import TestClient
from runtime_fixtures import command, context
from sqlalchemy import text
from test_owned_runtime import assessment_result

from advance_screening.api import create_app
from advance_screening.auth import OperatorIdentity
from advance_screening.delivery import resolve_recipients
from advance_screening.events import COMMAND_TOPIC, event, structured, unwrap
from advance_screening.handoff import (
    ACCEPTED_TOPIC,
    BUILD_TOPIC,
    PUBLICATION_TOPICS,
    REVOKED_TOPIC,
    cancellation,
    outgoing,
    site_identity,
)
from advance_screening.kafka_topics import provision_owned_topics
from advance_screening.publication import publication_status
from advance_screening.queue import Lease, Queue
from advance_screening.repository import Repository


def test_neutral_site_contract_has_no_receiver_or_build_command() -> None:
    material = context()
    material["url"] = "https://EXAMPLE.gov:443/research/bonds?year=2026"
    lease = Lease("job", "frontier", 1, 1, "worker", material)
    intent = outgoing(lease, "ACCEPT", assessment_result())
    assert intent is not None and intent[0] == ACCEPTED_TOPIC
    envelope = json.loads(intent[1])
    validate_event("AdvanceScreeningSiteAccepted", envelope)
    data = envelope["data"]
    assert (
        data["subject_scope"] == "SITE" and data["site_url"] == "https://example.gov/"
    )
    assert envelope["subject"] == data["site_id"]
    assert (
        not {
            "recipient",
            "stage",
            "connector_build_request_id",
            "source_candidate_id",
            "page_url",
        }
        & data.keys()
    )
    assert resolve_recipients("advance-screening", ACCEPTED_TOPIC, intent[1]) == ()
    witness = unwrap(data["site_evidence"])
    assert witness["url"] == material["url"] and witness["acceptance_witness"] == "PAGE"
    assert (
        witness["text"]
        == material["features"]["value"]["handoff_request"]["document"]["text"]
    )
    revoked = cancellation(*intent)
    assert revoked[0] == REVOKED_TOPIC
    revocation = json.loads(revoked[1])
    validate_event("AdvanceScreeningSiteAcceptanceRevoked", revocation)
    assert revocation["data"]["acceptance_id"] == data["acceptance_id"]
    assert revocation["subject"] == envelope["subject"]
    assert resolve_recipients("advance-screening", *revoked) == ()


def test_opaque_provider_acceptance_preserves_request_confidence_and_material() -> None:
    result = assessment_result()
    result.update(
        {
            "classification_stage": "OPAQUE_PROVIDER_SITE",
            "request": {"messages": ["exact"]},
            "model_response": {"matches_policy": True, "confidence": 94},
            "confidence": 94,
            "confidence_kind": "MODEL_SELF_ASSESSMENT_UNCALIBRATED",
            "routing_policy": {"version": "STAND_SELF_ASSESSMENT_V1"},
            "quality_admitted": False,
            "collection": {"added_characters": 1000},
        }
    )
    intent = outgoing(
        Lease("job", "frontier", 1, 1, "worker", context()), "ACCEPT", result
    )
    assert intent is not None
    envelope = json.loads(intent[1])
    validate_event("AdvanceScreeningSiteAccepted", envelope)
    witness = unwrap(envelope["data"]["site_evidence"])
    assert witness["classification_response"] == result["model_response"]
    assert witness["classification_request"] == result["request"]
    assert witness["site_documents"] == result["documents"]
    assert witness["confidence"] == 94 and witness["quality_admitted"] is False


def test_provider_positive_score_is_preserved_without_relabeling_confidence() -> None:
    result = assessment_result()
    result.update(
        classification_stage="OPAQUE_PROVIDER_SITE",
        model_response={"matches_policy": True, "relevance_score": 86},
        relevance_score=86,
        score_kind="MODEL_POSITIVE_RELEVANCE_UNCALIBRATED",
        routing_policy={"version": "STAND_POSITIVE_RELEVANCE_V1"},
        collection={"added_characters": 1000},
        quality_admitted=False,
    )
    intent = outgoing(
        Lease("job", "frontier", 1, 1, "worker", context()), "ACCEPT", result
    )
    assert intent is not None
    envelope = json.loads(intent[1])
    validate_event("AdvanceScreeningSiteAccepted", envelope)
    witness = unwrap(envelope["data"]["site_evidence"])
    assert witness["relevance_score"] == 86
    assert witness["score_kind"] == "MODEL_POSITIVE_RELEVANCE_UNCALIBRATED"
    assert witness["confidence"] is None
    assert witness["classification_response"] == result["model_response"]


@pytest.mark.parametrize(
    "change",
    [
        "recipient",
        "build",
        "wrong_owner",
        "wrong_source",
        "operator_without_id",
        "automatic_with_id",
        "page_target",
    ],
)
def test_new_contract_rejects_ambiguous_or_addressed_acceptances(change: str) -> None:
    intent = outgoing(
        Lease("job", "frontier", 1, 1, "worker", context()),
        "ACCEPT",
        assessment_result(),
    )
    assert intent is not None
    envelope = copy.deepcopy(json.loads(intent[1]))
    data = envelope["data"]
    if change == "recipient":
        data["recipient"] = "connector-builder"
    elif change == "build":
        data["connector_build_request_id"] = "not-a-build-request"
    elif change == "wrong_owner":
        data["provenance"]["owner_context"] = "WEB_DISCOVERY_CRAWLER"
    elif change == "wrong_source":
        envelope["source"] = "urn:aelev:other"
    elif change == "operator_without_id":
        data["admission_basis"] = "OPERATOR_ACCEPT"
    elif change == "automatic_with_id":
        data["operator_relevance_decision_id"] = "not-a-human-decision"
    else:
        data["site_url"] = "https://example.gov/one-page"
    with pytest.raises(ValueError):
        validate_event("AdvanceScreeningSiteAccepted", envelope)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.gov/",
        "https://user:secret@example.gov/a",
        "https:///missing-host",
    ],
)
def test_site_identity_rejects_non_web_or_credentialed_targets(url: str) -> None:
    with pytest.raises(ValueError):
        site_identity(url)


def test_site_identity_is_origin_scoped_not_page_or_unverified_alias() -> None:
    assert site_identity("https://EXAMPLE.gov:443/a?q=x#fragment") == site_identity(
        "https://example.gov/b"
    )
    assert site_identity("https://www.example.gov/") != site_identity(
        "https://example.gov/"
    )
    assert site_identity("http://example.gov/") != site_identity("https://example.gov/")


def test_publication_stats_are_own_kafka_ack_not_a_consumer_receipt(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("one", context()))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    intent = outgoing(lease, "ACCEPT", result)
    assert intent is not None and queue.complete(lease, "ACCEPT", result, intent)
    stats = publication_status(repository.engine)
    assert stats["topics"][0]["pending"] == 1 and stats["topics"][0]["published"] == 0
    with repository.engine.begin() as connection:
        row = (
            connection.execute(text("SELECT partition_key,payload FROM stage_outbox"))
            .mappings()
            .one()
        )
        assert (
            row["partition_key"] == json.loads(bytes(row["payload"]))["data"]["site_id"]
        )
        connection.execute(text("UPDATE stage_outbox SET published_at=now()"))
    assert publication_status(repository.engine)["topics"][0]["published"] == 1
    queue.accept(COMMAND_TOPIC, "", command("one", context(), action="CANCEL"))
    stats = publication_status(repository.engine)
    assert stats["topics"][0]["published"] == 1 and stats["topics"][1]["pending"] == 1
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM delivery_archive")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM delivery_stream")
            ).scalar_one()
            == 0
        )
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(
            repository,
            auth,
            issuer="https://identity.invalid",
            client_id="advance-screening-swagger",
        )
    )
    assert browser.get("/publication").status_code == 401
    response = browser.get("/publication", headers={"Authorization": "Bearer opaque"})
    assert response.status_code == 200 and response.json()["topics"] == stats["topics"]


def test_cancelled_unpublished_acceptance_is_suppressed_not_pending(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("one", context()))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    assert queue.complete(lease, "ACCEPT", result, outgoing(lease, "ACCEPT", result))
    queue.accept(COMMAND_TOPIC, "", command("one", context(), action="CANCEL"))
    accepted, revoked = publication_status(repository.engine)["topics"]
    assert (accepted["pending"], accepted["suppressed"], revoked["pending"]) == (
        0,
        1,
        1,
    )


def test_legacy_recorded_build_request_still_cancels_without_conversion(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("legacy", context()))
    lease = queue.claim("worker")
    assert lease is not None
    raw = event(
        "ConnectorBuildRequestedV4",
        {
            "connector_build_request_id": "old-request",
            "source_candidate_id": "old-candidate",
            "source_candidate_revision": 1,
            "frontier_id": lease.frontier_id,
            "page_url": "https://example.gov/one-page",
            "policy_decision_id": "old-decision",
            "admission_basis": "AUTOMATIC_POLICY",
            "page_evidence": structured({}, "https://schemas.aelev.dev/test"),
        },
        identity="old-request",
        causation="old",
    )
    assert queue.complete(lease, "ACCEPT", assessment_result(), (BUILD_TOPIC, raw))
    queue.accept(COMMAND_TOPIC, "", command("legacy", context(), action="CANCEL"))
    with repository.engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT topic,payload FROM stage_outbox "
                    "ORDER BY created_at,event_id"
                )
            )
            .mappings()
            .all()
        )
    assert bytes(rows[0]["payload"]) == raw
    assert (
        json.loads(bytes(rows[1]["payload"]))["type"]
        == "com.aelev.connector-build-request-revoked.v1"
    )
    assert all(row["topic"] not in PUBLICATION_TOPICS for row in rows)


def admin_fixture(*, exists: bool = True, drift: bool = False) -> Mock:
    expected = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": "1048576",
        "min.insync.replicas": "1",
    }
    if drift:
        expected["retention.ms"] = "86400000"
    admin = Mock()
    topics = {
        name: Mock(
            error=None,
            partitions={
                index: Mock(replicas=[1], isrs=[1], leader=1, error=None)
                for index in range(6)
            },
        )
        for name in PUBLICATION_TOPICS
    }
    admin.list_topics.side_effect = [
        Mock(topics=topics if exists else {}),
        Mock(topics=topics),
    ]

    def create(items: list[NewTopic]) -> dict[str, Mock]:
        return {item.topic: Mock() for item in items}

    def describe(resources: list[ConfigResource]) -> dict[ConfigResource, Mock]:
        return {
            resource: Mock(
                result=Mock(
                    return_value={
                        key: Mock(value=value) for key, value in expected.items()
                    }
                )
            )
            for resource in resources
        }

    admin.create_topics.side_effect = create
    admin.describe_configs.side_effect = describe
    return admin


@pytest.mark.parametrize("exists", [True, False])
def test_owned_provisioner_is_idempotent_and_never_creates_builder_topics(
    exists: bool,
) -> None:
    admin = admin_fixture(exists=exists)
    provision_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        min_insync_replicas=1,
        max_message_bytes=1048576,
        admin_factory=lambda _configuration: admin,
    )
    assert admin.create_topics.call_count == (0 if exists else 2)
    assert {
        call.args[0][0].topic for call in admin.create_topics.call_args_list
    } <= PUBLICATION_TOPICS
    admin.alter_configs.assert_not_called()


def test_owned_provisioner_rejects_retention_drift_without_altering() -> None:
    admin = admin_fixture(drift=True)
    with pytest.raises(RuntimeError, match="CONFIG_MISMATCH"):
        provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            min_insync_replicas=1,
            max_message_bytes=1048576,
            admin_factory=lambda _configuration: admin,
        )
    admin.alter_configs.assert_not_called()


def test_owned_provisioner_waits_for_metadata_without_recreating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from advance_screening import kafka_topics

    admin = admin_fixture(exists=False)
    ready = Mock(
        topics={
            name: Mock(
                error=None,
                partitions={
                    i: Mock(replicas=[1], isrs=[1], leader=1, error=None)
                    for i in range(6)
                },
            )
            for name in PUBLICATION_TOPICS
        }
    )
    admin.list_topics.side_effect = [Mock(topics={}), Mock(topics={}), ready]
    sleeper = Mock()
    monkeypatch.setattr(kafka_topics.time, "sleep", sleeper)
    provision_owned_topics(
        {},
        partitions=6,
        replication_factor=1,
        min_insync_replicas=1,
        max_message_bytes=1048576,
        admin_factory=lambda _configuration: admin,
    )
    assert admin.create_topics.call_count == 2
    assert admin.list_topics.call_count == 3
    sleeper.assert_called_once()
    admin.alter_configs.assert_not_called()


def test_owned_provisioner_metadata_timeout_does_not_repeat_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from advance_screening import kafka_topics

    admin = admin_fixture(exists=False)
    admin.list_topics.side_effect = [Mock(topics={}), Mock(topics={})]
    clock = [0.0]

    def advance(_seconds: float) -> None:
        clock[0] = 16.0

    monkeypatch.setattr(
        kafka_topics,
        "time",
        Mock(
            monotonic=lambda: clock[0],
            sleep=advance,
        ),
    )
    with pytest.raises(RuntimeError, match="METADATA_NOT_READY"):
        provision_owned_topics(
            {},
            partitions=6,
            replication_factor=1,
            min_insync_replicas=1,
            max_message_bytes=1048576,
            admin_factory=lambda _configuration: admin,
        )
    assert admin.create_topics.call_count == 2
    assert admin.list_topics.call_count == 2
    admin.alter_configs.assert_not_called()
