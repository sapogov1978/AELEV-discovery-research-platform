"""Current evidence and contradiction checks do not replace the model verdict."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening.compute_provider import (
    OpaqueComputeProvider,
    ProviderFailure,
    validate_activity,
)
from advance_screening.events import digest, encode


def answer(state: str, outcome: str) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "model_response": {
            "matches_policy": True,
            "relevance_score": 80,
            "rationale": "Current supplied material supports this assessment.",
            "site_state": state,
            "activity_evidence": (
                []
                if state == "UNKNOWN"
                else [
                    {
                        "evidence_url": "https://example.invalid/notice",
                        "excerpt": "Service ended. All operations are closed.",
                    }
                ]
            ),
        },
    }


DOCUMENTS = [
    {
        "url": "https://example.invalid/notice",
        "text": "Service ended.\nAll operations are closed. This is an archive.",
    }
]


@pytest.mark.parametrize(
    "state,outcome",
    [
        ("CLOSED", "ACCEPT"),
        ("CLOSED", "REVIEW"),
        ("UNKNOWN", "ACCEPT"),
        ("UNKNOWN", "REJECT"),
    ],
)
def test_contradiction_is_rejected_without_relabelling(
    state: str, outcome: str
) -> None:
    value = answer(state, outcome)
    before = encode(value)
    with pytest.raises(ProviderFailure, match="ACTIVITY_RESULT_INVALID"):
        validate_activity(value, DOCUMENTS)
    assert encode(value) == before


def test_closed_reject_and_uncertain_review_are_valid_contracts() -> None:
    validate_activity(answer("CLOSED", "REJECT"), DOCUMENTS)
    validate_activity(answer("UNKNOWN", "REVIEW"), DOCUMENTS)


@pytest.mark.parametrize(
    "url,excerpt",
    [
        ("https://unobserved.invalid/", "Service ended."),
        ("https://example.invalid/notice", "SERVICE ENDED."),
        ("https://example.invalid/notice", "Service remains active."),
    ],
)
def test_quote_must_belong_to_exact_current_document(url: str, excerpt: str) -> None:
    value = answer("CLOSED", "REJECT")
    value["model_response"]["activity_evidence"] = [
        {"evidence_url": url, "excerpt": excerpt}
    ]
    with pytest.raises(ProviderFailure, match="ACTIVITY_EVIDENCE_INVALID"):
        validate_activity(value, DOCUMENTS)


def test_accept_requires_active_matching_material() -> None:
    value = answer("ACTIVE", "ACCEPT")
    value["model_response"]["matches_policy"] = False
    with pytest.raises(ProviderFailure, match="ACTIVITY_RESULT_INVALID"):
        validate_activity(value, DOCUMENTS)
    value["model_response"]["matches_policy"] = True
    value["model_response"]["activity_evidence"] = []
    with pytest.raises(ProviderFailure, match="ACTIVITY_RESULT_INVALID"):
        validate_activity(value, DOCUMENTS)


def test_legacy_release_stays_readable_but_cannot_start_new_inference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    raw = encode(
        {
            "schema_version": 1,
            "owner": "advance-screening",
            "task": "SITE_RELEVANCE",
            "capabilities": ["INFERENCE"],
        }
    )
    provider = OpaqueComputeProvider.selected(raw, digest(raw))
    probe = Mock()
    monkeypatch.setattr(provider.client, "status", probe)
    with pytest.raises(ProviderFailure, match="SEMANTIC_CONTRACT_REQUIRED"):
        provider.ready()
    probe.assert_not_called()
    ready = Mock()
    monkeypatch.setattr(provider, "ready", ready)
    with pytest.raises(ProviderFailure, match="SEMANTIC_CONTRACT_REQUIRED"):
        provider.classify({})
    ready.assert_not_called()
