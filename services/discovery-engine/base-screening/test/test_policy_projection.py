from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text

from base_screening.policy_projection import (
    LOCALIZATION_RESULT_TOPIC_V4,
    PUBLISHED_TOPIC_V4,
    accept_localization_provided,
    accept_policy_published,
    translation_units,
)
from base_screening.repository import Repository
from base_screening.schema import metadata

DATABASE_URL = os.getenv("AELEV_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    DATABASE_URL is None,
    reason="AELEV_TEST_DATABASE_URL is required for PostgreSQL integration",
)


def _digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _reset() -> None:
    assert DATABASE_URL is not None
    engine = create_engine(DATABASE_URL)
    metadata.create_all(engine)
    names = ", ".join(
        engine.dialect.identifier_preparer.quote(table.name)
        for table in metadata.sorted_tables
    )
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE"))
        connection.execute(
            text("""
                INSERT INTO process_control(role, desired_state)
                VALUES
                    ('durable-delivery', 'RUNNING'),
                    ('snapshot-recovery', 'RUNNING'),
                    ('triage', 'PAUSED'),
                    ('outbox', 'RUNNING'),
                    ('delta-consumer', 'RUNNING')
            """)
        )


def _definition() -> dict[str, object]:
    return {
        "title": "Public research information",
        "description": "Public information relevant to the declared research scope.",
        "source_language": "en",
        "positive_terms": ["climate observatory", "biodiversity monitoring"],
        "negative_terms": ["casino", "celebrity news"],
        "target_actions": ["read a public agency API", "subscribe to public data"],
    }


def _event(name: str, event_type: str, data: dict[str, object]) -> bytes:
    event_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    payload: dict[str, object] = {
        "specversion": "1.0",
        "id": event_id,
        "source": "urn:aelev:policy-management",
        "type": event_type,
        "time": now,
        "subject": "policy/active",
        "datacontenttype": "application/json",
        "dataschema": f"https://schemas.aelev.dev/events/v1#/$defs/{name}",
        "correlationid": event_id,
        "causationid": event_id,
        "traceparent": "00-" + uuid.uuid4().hex + "-0000000000000001-01",
        "data": {
            "recorded_at": now,
            "schema_version": "4.0.0" if name.endswith("V4") else "3.0.0",
            "provenance": {
                "owner_context": "POLICY_MANAGEMENT",
                "producer_id": "policy-management",
                "producer_version": "0.1.0",
                "input_refs": [],
            },
            **data,
        },
    }
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _published(definition: dict[str, object], policy_ref: str) -> bytes:
    return _event(
        "PolicyPublishedV4",
        "com.aelev.policy-published.v4",
        {
            "publication_id": str(uuid.uuid4()),
            "policy_ref": policy_ref,
            **definition,
            "activated_at": datetime.now(UTC).isoformat(),
        },
    )


def _policy_ref(definition: dict[str, object]) -> str:
    return _digest(
        json.dumps(
            definition,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )


def test_projection_is_idempotent_and_requests_only_a_missing_language() -> None:
    assert DATABASE_URL is not None
    _reset()
    engine = create_engine(DATABASE_URL)
    definition = _definition()
    policy_ref = _policy_ref(definition)
    published = _published(definition, policy_ref)

    accept_policy_published(
        engine, published, topic=PUBLISHED_TOPIC_V4, partition=0, offset=1
    )
    accept_policy_published(
        engine, published, topic=PUBLISHED_TOPIC_V4, partition=0, offset=1
    )

    repository = Repository(DATABASE_URL, policy_management_required=True)
    policy = repository.active_exploration_policy()
    assert policy.pms_policy_ref == policy_ref
    assert repository.localized_subject_profile(policy, "de")["state"] == "PENDING"
    with engine.connect() as connection:
        event = connection.execute(
            text(
                "SELECT payload FROM outbox_event "
                "WHERE topic='policy.localization-requests.v4'"
            )
        ).scalar_one()
        projected = connection.execute(
            text("SELECT count(*) FROM policy_snapshot_projection")
        ).scalar_one()
    request = json.loads(bytes(event))
    assert projected == 1
    assert "policy_key" not in request["data"]
    assert "version" not in request["data"]
    assert set(request["data"]) == {
        "recorded_at",
        "schema_version",
        "provenance",
        "request_id",
        "target_language",
        "requested_by",
    }

    source_language, _, lines = translation_units(definition)
    translated = [f"de:{line}" for line in lines]
    localization_ref = _digest(
        json.dumps(
            {
                "policy_ref": policy_ref,
                "target_language": "de",
                "lines": translated,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    localized = {
        "title": translated[0],
        "description": translated[1],
        "positive_terms": translated[2:4],
        "negative_terms": translated[4:6],
        "target_actions": translated[6:],
    }
    provided = _event(
        "PolicyLocalizationProvidedV4",
        "com.aelev.policy-localization-provided.v4",
        {
            "request_id": request["data"]["request_id"],
            "policy_ref": policy_ref,
            "source_language": source_language,
            "target_language": "de",
            "status": "READY",
            **localized,
            "localization_ref": localization_ref,
            "error_code": "",
        },
    )
    accept_localization_provided(
        engine, provided, topic=LOCALIZATION_RESULT_TOPIC_V4, partition=0, offset=2
    )
    accept_localization_provided(
        engine, provided, topic=LOCALIZATION_RESULT_TOPIC_V4, partition=0, offset=2
    )

    refreshed = Repository(DATABASE_URL, policy_management_required=True)
    assert refreshed.localized_subject_profile(policy, "de")["state"] == "READY"


def test_projection_rejects_same_event_identity_with_different_bytes() -> None:
    assert DATABASE_URL is not None
    _reset()
    engine = create_engine(DATABASE_URL)
    definition = _definition()
    published = _published(definition, _policy_ref(definition))
    accept_policy_published(
        engine, published, topic=PUBLISHED_TOPIC_V4, partition=0, offset=1
    )
    conflicting = json.loads(published)
    conflicting["data"]["title"] = "Conflicting title"
    raw = json.dumps(
        conflicting, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    with pytest.raises(ValueError, match="POLICY_EVENT_ID_CONFLICT"):
        accept_policy_published(
            engine, raw, topic=PUBLISHED_TOPIC_V4, partition=0, offset=2
        )
