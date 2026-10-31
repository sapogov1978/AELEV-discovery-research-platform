"""Deep Screening domain boundary and evidence validation tests."""

from __future__ import annotations

import hashlib
import json
from typing import cast

import pytest

from deep_screening.contracts import (
    ACCEPTED_TYPE,
    PACKAGE_TYPE,
    USER_ADMITTED_TYPE,
    cloud_event,
    parse_advance_event,
    parse_scope_event,
    validate_model_output,
    validate_operator_output,
)
from deep_screening.research import Document, ResearchResult, verify_evidence


def sha(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def accepted_event() -> bytes:
    site_id = sha(b"https://example.test/")
    return json.dumps(
        {
            "specversion": "1.0",
            "id": "00000000-0000-4000-8000-000000000001",
            "source": "urn:aelev:advance-screening",
            "type": ACCEPTED_TYPE,
            "subject": site_id,
            "data": {
                "acceptance_id": "acceptance:one",
                "site_id": site_id,
                "site_url": "https://EXAMPLE.test/",
                "policy_ref": sha(b"policy"),
                "source_job_id": "advance-job:one",
                "frontier_id": "frontier:one",
            },
        }
    ).encode()


def test_accepted_event_is_normalized_at_the_owner_boundary() -> None:
    event_id, event_type, data = parse_advance_event(accepted_event())
    assert event_id.endswith("0001")
    assert event_type == ACCEPTED_TYPE
    assert data["site_url"] == "https://example.test/"


def test_location_cannot_escape_the_accepted_site() -> None:
    with pytest.raises(ValueError, match="DSS_LOCATION_OUTSIDE_SITE"):
        validate_model_output(
            {
                "decision": "SUITABLE",
                "locations": [
                    {
                        "kind": "PAGE",
                        "url": "https://other.test/news",
                        "semantic_role": "news",
                        "hierarchy": ["https://example.test/"],
                        "evidence_url": "https://example.test/",
                        "evidence_digest": sha(b"page"),
                    }
                ],
                "unknown_scope": "Only a bounded sample was read.",
            },
            site_url="https://example.test/",
        )


def test_location_cannot_change_the_accepted_origin_scheme() -> None:
    with pytest.raises(ValueError, match="DSS_LOCATION_OUTSIDE_SITE"):
        validate_model_output(
            {
                "decision": "SUITABLE",
                "locations": [
                    {
                        "kind": "PAGE",
                        "url": "http://example.test/news",
                        "semantic_role": "news",
                        "hierarchy": ["https://example.test/"],
                        "evidence_url": "https://example.test/",
                        "evidence_digest": sha(b"page"),
                    }
                ],
                "unknown_scope": "Only a bounded sample was read.",
            },
            site_url="https://example.test/",
        )


def test_positive_result_requires_exact_observed_evidence() -> None:
    body_digest = sha(b"page")
    research = ResearchResult(
        documents=(
            Document(
                url="https://example.test/",
                status=200,
                content_digest=body_digest,
                text="Sources",
                links=("https://example.test/publications/",),
            ),
        ),
        candidate_count=1,
        budget_exhausted=False,
    )
    result = validate_model_output(
        {
            "decision": "SUITABLE",
            "locations": [
                {
                    "kind": "SECTION",
                    "url": "https://example.test/publications/",
                    "semantic_role": "public-research",
                    "hierarchy": [
                        "https://example.test/",
                        "https://example.test/publications/",
                    ],
                    "evidence_url": "https://example.test/",
                    "evidence_digest": body_digest,
                }
            ],
            "unknown_scope": "Only linked pages in the bounded sample were read.",
        },
        site_url="https://example.test/",
    )
    verify_evidence(result, research)


def test_package_event_has_stable_deep_screening_identity() -> None:
    payload = cloud_event(PACKAGE_TYPE, "site/sha256:example", {"value": 1})
    event = json.loads(payload)
    assert event["source"] == "urn:aelev:deep-screening"
    assert event["type"] == PACKAGE_TYPE
    assert {"correlationid", "causationid", "traceparent"}.issubset(event)
    repeated = json.loads(
        cloud_event(PACKAGE_TYPE, "site/sha256:example", {"value": 1})
    )
    assert repeated["id"] == event["id"]


def test_user_list_admission_is_normalized_and_keeps_override() -> None:
    site_id = sha(b"https://example.test/")
    raw = json.dumps(
        {
            "specversion": "1.0",
            "id": "scope-event:one",
            "source": "urn:aelev:discovery-scope",
            "type": USER_ADMITTED_TYPE,
            "subject": site_id,
            "data": {
                "admission_id": "user-domain-admission:one",
                "entry_id": "user-domain-entry:one",
                "scope_revision": 2,
                "list_version": 1,
                "list_digest": sha(b"list-version-1"),
                "site_id": site_id,
                "site_url": "https://EXAMPLE.test/",
                "override_previous_stages": True,
            },
        }
    ).encode()
    _, event_type, data = parse_scope_event(raw)
    assert event_type == USER_ADMITTED_TYPE
    assert data["site_url"] == "https://example.test/"
    assert data["override_previous_stages"] is True


def test_operator_locations_are_model_guidance_not_evidence() -> None:
    value = validate_operator_output(
        {
            "action": "SUITABLE",
            "reason": "Operator confirmed a research section",
            "comment": "Visible in the main navigation",
            "unknown_scope": "Other sections were not reviewed.",
            "locations": [
                {
                    "kind": "SECTION",
                    "url": "https://example.test/research/",
                    "semantic_role": "research",
                }
            ],
        },
        site_url="https://example.test/",
    )
    guidance = cast(dict[str, object], value["guidance"])
    location = cast(list[dict[str, object]], guidance["urls"])[0]
    assert location == {
        "url": "https://example.test/research/",
        "description": "research",
        "content_shape_hint": "SECTION",
        "position": 0,
    }
    assert "evidence_digest" not in location
    assert "hierarchy" not in location


def test_operator_can_select_a_domain_without_suggesting_urls() -> None:
    value = validate_operator_output(
        {
            "action": "SUITABLE",
            "reason": "The domain is useful",
            "comment": "Research public publications",
            "unknown_scope": "The exact locations are not known.",
            "locations": [],
        },
        site_url="https://example.test/",
    )
    guidance = cast(dict[str, object], value["guidance"])
    assert guidance["urls"] == []
    assert guidance["notes"] == "Research public publications"


def test_operator_cannot_add_another_origin() -> None:
    with pytest.raises(ValueError, match="DSS_LOCATION_OUTSIDE_SITE"):
        validate_operator_output(
            {
                "action": "SUITABLE",
                "reason": "Invalid external section",
                "comment": "",
                "unknown_scope": "Not reviewed.",
                "locations": [
                    {
                        "kind": "SECTION",
                        "url": "https://other.test/research/",
                        "semantic_role": "research",
                    }
                ],
            },
            site_url="https://example.test/",
        )


def test_operator_supplied_hierarchy_is_ignored() -> None:
    value = validate_operator_output(
        {
            "action": "SUITABLE",
            "reason": "Operator confirmed a page",
            "comment": "",
            "unknown_scope": "Not reviewed.",
            "locations": [
                {
                    "kind": "PAGE",
                    "url": "https://example.test/research/report",
                    "semantic_role": "public report",
                    "hierarchy": ["https://other.test/fabricated-parent"],
                }
            ],
        },
        site_url="https://example.test/",
    )
    guidance = cast(dict[str, object], value["guidance"])
    location = cast(list[dict[str, object]], guidance["urls"])[0]
    assert location["url"] == "https://example.test/research/report"
    assert "hierarchy" not in location


def test_operator_guidance_is_included_in_model_input() -> None:
    research = ResearchResult(documents=(), candidate_count=0, budget_exhausted=False)
    selection: dict[str, object] = {
        "verdict": "SUITABLE",
        "decision_id": "operator-decision:one",
        "guidance": {"urls": [], "notes": "Find public updates"},
    }
    assert (
        research.model_input("https://example.test/", selection)["operator_selection"]
        == selection
    )


def test_exact_target_rejects_sibling_tenant_and_groups_access_points() -> None:
    evidence = "sha256:" + "a" * 64
    result = validate_model_output(
        {
            "decision": "SUITABLE",
            "unknown_scope": "Only the selected channel was inspected.",
            "candidates": [
                {
                    "seed_url": "https://t.me/world_economics_news",
                    "description": "Economics channel",
                    "access_points": [
                        {
                            "url": "https://t.me/world_economics_news/42",
                            "description": "Channel post",
                            "evidence_url": "https://t.me/world_economics_news/42",
                            "evidence_digest": evidence,
                        }
                    ],
                }
            ],
        },
        site_url="https://t.me/world_economics_news",
    )
    assert len(cast(list[dict[str, object]], result["candidates"])) == 1
    with pytest.raises(ValueError, match="DSS_LOCATION_OUTSIDE_TARGET"):
        validate_operator_output(
            {
                "action": "SUITABLE",
                "reason": "Wrong sibling",
                "comment": "",
                "unknown_scope": "Not reviewed.",
                "locations": [
                    {
                        "url": "https://t.me/students_drunk_parties",
                        "semantic_role": "Unrelated channel",
                    }
                ],
            },
            site_url="https://t.me/world_economics_news",
        )
