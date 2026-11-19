from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from jsonschema import ValidationError

from policy_management.contracts import event, validate_event


def test_localization_request_contract_has_only_language_and_request_identity() -> None:
    now = datetime.now(UTC).isoformat()
    raw, digest = event(
        "PolicyLocalizationRequestedV4",
        event_id="00000000-0000-4000-8000-000000000010",
        subject="policy/active",
        correlation_id="00000000-0000-4000-8000-000000000010",
        causation_id="00000000-0000-4000-8000-000000000010",
        producer="base-screening",
        owner_context="WEB_DISCOVERY_CRAWLER",
        data={
            "recorded_at": now,
            "request_id": "00000000-0000-4000-8000-000000000010",
            "target_language": "ru",
            "requested_by": "base-screening",
        },
    )
    assert b'"version"' not in raw
    assert b'"policy_key"' not in raw
    assert b'"policy_ref"' not in raw
    assert digest.startswith("sha256:")


def test_publication_contains_only_symmetric_topic_declaration() -> None:
    now = datetime.now(UTC).isoformat()
    raw, _ = event(
        "PolicyPublishedV4",
        event_id="00000000-0000-4000-8000-000000000020",
        subject="policy/sha256",
        correlation_id="00000000-0000-4000-8000-000000000020",
        causation_id="00000000-0000-4000-8000-000000000020",
        data={
            "recorded_at": now,
            "publication_id": "00000000-0000-4000-8000-000000000020",
            "policy_ref": "sha256:" + "1" * 64,
            "source_language": "en",
            "title": "Public research information",
            "description": (
                "Public information relevant to the declared research scope."
            ),
            "positive_terms": ["climate observatory"],
            "negative_terms": ["casino"],
            "target_actions": ["review a public document"],
            "activated_at": now,
        },
    )
    validate_event("PolicyPublishedV4", json.loads(raw))
    for removed in (
        b"content_schema",
        b"subject_profile",
        b"excluded_topics",
        b"similarity_bps",
        b"model_ref",
    ):
        assert removed not in raw


def test_ready_localization_requires_both_polarities() -> None:
    now = datetime.now(UTC).isoformat()
    with pytest.raises(ValidationError):
        event(
            "PolicyLocalizationProvidedV4",
            event_id="00000000-0000-4000-8000-000000000030",
            subject="policy/sha256",
            correlation_id="00000000-0000-4000-8000-000000000010",
            causation_id="00000000-0000-4000-8000-000000000020",
            data={
                "recorded_at": now,
                "request_id": "00000000-0000-4000-8000-000000000010",
                "policy_ref": "sha256:" + "1" * 64,
                "source_language": "en",
                "target_language": "ru",
                "status": "READY",
                "title": "Тема",
                "description": "Описание",
                "positive_terms": ["центральный банк"],
                "negative_terms": [],
                "target_actions": ["проверить публичный документ"],
                "localization_ref": "sha256:" + "2" * 64,
                "error_code": "",
            },
        )
