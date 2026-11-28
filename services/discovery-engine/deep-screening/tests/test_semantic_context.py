"""Pure contract checks; these synthetic cases are not model-quality evidence."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from research_fixtures import ORIGIN, PDF, Source
from semantic_fixtures import model_output, publication

from deep_screening import research
from deep_screening.contracts import (
    SEMANTIC_PROFILE,
    digest,
    encode,
    validate_model_output,
)
from deep_screening.policy_projection import (
    PolicyContextError,
    parse_publication,
    validate_subject_snapshot,
)
from deep_screening.research import Document, ResearchResult, verify_evidence


def snapshot() -> dict[str, object]:
    return parse_publication(encode(publication()), "policy.published.v4")["snapshot"]


@pytest.mark.parametrize("role", ["SENSOR", "ACTOR", "BOTH"])
def test_worker_fixture_uses_current_collected_bytes_for_every_typed_proof(
    role: str,
) -> None:
    body = b"<article>Synthetic current research material.</article>"
    source = Source({ORIGIN: (200, {"content-type": "text/html"}, body)})
    collected = research.research_site(
        source,
        ORIGIN,
        subject_snapshot=snapshot(),
        semantic_profile=SEMANTIC_PROFILE,
    )
    documents = cast(
        list[dict[str, object]], collected.model_input(ORIGIN)["documents"]
    )
    document = next(item for item in documents if item["url"] == ORIGIN)
    assert document["content_digest"] == digest(body)
    result = validate_model_output(
        model_output(document, role), site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    verify_evidence(result, collected)


def feedback() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "policy_ref": snapshot()["policy_ref"],
        "examples": [
            {
                "case_id": "approved-owner-case",
                "input": {
                    "url": "https://past.example/",
                    "material_digest": digest(b"old"),
                    "excerpt": "A loading placeholder.",
                },
                "correct_labels": ["REVIEW"],
                "reason": "A placeholder did not establish a useful capability.",
            }
        ],
    }


@pytest.mark.parametrize("uncollected_endpoint", [False, True])
def test_documented_actor_keeps_current_document_boundary(
    uncollected_endpoint: bool,
) -> None:
    """Documentary capability is representable without pretending to call its API."""
    body = (
        b"<p>Official reference: POST /v1/observation-requests accepts a subject "
        b"and returns a request ID. An account and API key are required.</p>"
    )
    source = Source({ORIGIN: (200, {"content-type": "text/html"}, body)})
    observed = research.research_site(
        source,
        ORIGIN,
        subject_snapshot=snapshot(),
        semantic_profile=SEMANTIC_PROFILE,
    )
    documents = cast(list[dict[str, object]], observed.model_input(ORIGIN)["documents"])
    document = next(item for item in documents if item["url"] == ORIGIN)
    response = model_output(document, "ACTOR")
    point = response["candidates"][0]["access_points"][0]
    point["proofs"][0]["explanation"] = (
        "Indirect documentary evidence: the current official reference describes "
        "submitting an observation request and receiving a request ID. Account "
        "access and an API key are prerequisites; no operation was executed."
    )
    response["unknown_scope"] = (
        "The documented action, credentials and account permissions were not tested."
    )
    if uncollected_endpoint:
        point["url"] = ORIGIN + "v1/observation-requests"
    normalized = validate_model_output(
        response, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    if uncollected_endpoint:
        with pytest.raises(ValueError, match="DSS_MODEL_ACCESS_POINT_NOT_COLLECTED"):
            verify_evidence(normalized, observed)
    else:
        verify_evidence(normalized, observed)
    assert all("v1/observation-requests" not in url for url in source.calls)


def collected(*documents: Document) -> ResearchResult:
    return ResearchResult(
        documents,
        0,
        False,
        observed_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        subject_snapshot=snapshot(),
        semantic_profile=SEMANTIC_PROFILE,
    )


def output(role: str = "SENSOR") -> dict[str, Any]:
    kinds = {
        "SENSOR": ["UPDATE_CONTINUITY"],
        "ACTOR": ["AVAILABLE_INTERACTION"],
        "BOTH": ["UPDATE_CONTINUITY", "AVAILABLE_INTERACTION"],
    }[role]
    return {
        "decision": "SUITABLE",
        "candidates": [
            {
                "seed_url": ORIGIN,
                "description": "A synthetic source hypothesis",
                "access_points": [
                    {
                        "url": ORIGIN,
                        "description": "A bounded observation surface",
                        "evidence_url": ORIGIN,
                        "evidence_digest": digest(b"source"),
                        "role": role,
                        "proofs": [
                            {
                                "kind": kind,
                                "evidence_url": ORIGIN,
                                "evidence_digest": digest(b"source"),
                                "explanation": (
                                    "The fixture describes the observed capability."
                                ),
                            }
                            for kind in kinds
                        ],
                    }
                ],
            }
        ],
        "unknown_scope": "Synthetic input does not prove live usefulness.",
    }


@pytest.mark.parametrize("major", [3, 4])
def test_exact_pms_projection_excludes_actions_but_keeps_full_policy_identity(
    major: int,
) -> None:
    event = publication(major)
    value = parse_publication(encode(event), f"policy.published.v{major}")
    projected = value["snapshot"]
    assert projected["policy_ref"] == event["data"]["policy_ref"]
    assert "target_actions" not in projected
    assert validate_subject_snapshot(projected) == projected
    assert set(projected) == {
        "policy_ref",
        "publication_id",
        "snapshot_digest",
        "title",
        "description",
        "source_language",
        "positive_terms",
        "negative_terms",
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", "urn:aelev:other-owner"),
        ("type", "com.aelev.policy-published.v3"),
        ("subject", "policy/" + digest(b"wrong")),
    ],
)
def test_foreign_or_inconsistent_pms_publication_is_refused(
    field: str, value: str
) -> None:
    event = publication()
    event[field] = value
    with pytest.raises(PolicyContextError):
        parse_publication(encode(event), "policy.published.v4")


def test_full_policy_digest_includes_actions_without_exposing_them() -> None:
    event = publication()
    event["data"]["target_actions"] = ["A different downstream action"]
    with pytest.raises(PolicyContextError, match="DIGEST_MISMATCH"):
        parse_publication(encode(event), "policy.published.v4")


def test_snapshot_cannot_add_actions_or_change_thematic_fields() -> None:
    value = snapshot()
    with pytest.raises(PolicyContextError):
        validate_subject_snapshot({**value, "target_actions": ["not allowed"]})
    with pytest.raises(PolicyContextError, match="DIGEST_MISMATCH"):
        validate_subject_snapshot({**value, "title": "different"})


def test_v2_input_has_exact_theme_feedback_and_real_collection_timestamp() -> None:
    result = collected(
        Document(ORIGIN, 200, digest(b"source"), "Observed material", ())
    )
    value = result.model_input(ORIGIN, quality_feedback=feedback())
    assert value["semantic_profile"] == SEMANTIC_PROFILE
    assert value["subject_snapshot"] == snapshot()
    assert value["observed_at"] == result.observed_at
    assert value["quality_feedback"] == feedback()
    assert value["instruction_digest"] == research.INSTRUCTION_DIGEST
    assert "target_actions" not in cast(dict[str, object], value["subject_snapshot"])


def test_legacy_constructor_and_instruction_remain_read_compatible() -> None:
    result = ResearchResult((), 0, False, (), 0, ())
    assert (
        result.model_input(ORIGIN)["instruction_digest"]
        == research.LEGACY_INSTRUCTION_DIGEST
    )
    assert "semantic_profile" not in result.model_input(ORIGIN)


def test_missing_theme_is_rejected_before_any_fetch() -> None:
    source = Source({})
    with pytest.raises(PolicyContextError, match="MISSING_POLICY_CONTEXT"):
        research.research_site(source, ORIGIN, semantic_profile=SEMANTIC_PROFILE)
    assert source.calls == []


def test_context_is_counted_during_collection_not_only_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = collected()
    seed = research.replace(seed, quality_feedback=feedback())
    maximum = len(encode(seed.input_value(ORIGIN, None))) + 250
    monkeypatch.setattr(research, "MAX_MODEL_INPUT", maximum)
    source = Source(
        {
            ORIGIN: (
                200,
                {"content-type": "text/html"},
                b"<p>" + b"observations " * 500 + b"</p>",
            )
        }
    )
    saved: list[research.Document] = []

    def save(document: research.Document, _kind: str) -> str:
        saved.append(document)
        return document.content_digest

    with pytest.raises(research.ResearchError, match="DOCUMENT_INPUT_BUDGET_EXCEEDED"):
        research.research_site(
            source,
            ORIGIN,
            snapshot_sink=save,
            subject_snapshot=snapshot(),
            quality_feedback=feedback(),
            semantic_profile=SEMANTIC_PROFILE,
        )
    assert saved[-1].body == source.responses[ORIGIN][2]
    assert saved[-1].blocker is None


@pytest.mark.parametrize("role", ["SENSOR", "ACTOR", "BOTH"])
def test_current_role_proofs_survive_normalization(role: str) -> None:
    value = validate_model_output(
        output(role), site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    point = cast(dict[str, Any], value)["candidates"][0]["access_points"][0]
    assert point["role"] == role
    verify_evidence(
        value,
        collected(Document(ORIGIN, 200, digest(b"source"), "Observed material", ())),
    )


def test_both_requires_both_proof_kinds_and_closed_fields() -> None:
    value = output("BOTH")
    point = value["candidates"][0]["access_points"][0]
    point["proofs"] = point["proofs"][:1]
    with pytest.raises(ValueError, match="ROLE_PROOF_MISSING"):
        validate_model_output(value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE)
    point["proofs"] = output("BOTH")["candidates"][0]["access_points"][0]["proofs"]
    point["invented"] = True
    with pytest.raises(ValueError, match="ACCESS_POINT_INVALID"):
        validate_model_output(value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE)


def test_role_does_not_silently_discard_an_extra_capability_kind() -> None:
    value = output("BOTH")
    value["candidates"][0]["access_points"][0]["role"] = "SENSOR"
    with pytest.raises(ValueError, match="ROLE_PROOF_MISSING"):
        validate_model_output(value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE)


def test_observed_but_uncollected_links_are_not_new_profile_surfaces() -> None:
    value = output()
    value["candidates"][0]["access_points"][0]["url"] = ORIGIN + "not-collected"
    parsed = validate_model_output(
        value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    result = collected(
        Document(
            ORIGIN, 200, digest(b"source"), "Observed", (ORIGIN + "not-collected",)
        )
    )
    with pytest.raises(ValueError, match="ACCESS_POINT_NOT_COLLECTED"):
        verify_evidence(parsed, result)
    # The historical profile keeps its original observed-link semantics.
    verify_evidence(parsed, ResearchResult(result.documents, 0, False))


@pytest.mark.parametrize("stamp", ["2026-01-01T00:00:00", "2999-01-01T00:00:00Z"])
def test_new_profile_requires_aware_nonfuture_observation_time(stamp: str) -> None:
    with pytest.raises(research.ResearchError, match="OBSERVED_AT_INVALID"):
        research.replace(collected(), observed_at=stamp).model_input(ORIGIN)


def test_feedback_is_never_evidence_for_the_current_result() -> None:
    value = output()
    point = value["candidates"][0]["access_points"][0]
    point["proofs"][0]["evidence_url"] = ORIGIN + "uncollected"
    point["proofs"][0]["evidence_digest"] = digest(b"old")
    parsed = validate_model_output(
        value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    with pytest.raises(ValueError, match="PROOF_NOT_OBSERVED"):
        verify_evidence(
            parsed,
            collected(
                Document(ORIGIN, 200, digest(b"source"), "Observed material", ())
            ),
        )


def test_native_media_proofs_do_not_require_a_text_quotation() -> None:
    value = output()
    value["candidates"][0]["seed_url"] = ORIGIN + "report.pdf"
    point = value["candidates"][0]["access_points"][0]
    point["evidence_url"] = point["proofs"][0]["evidence_url"] = ORIGIN + "report.pdf"
    point["url"] = ORIGIN + "report.pdf"
    point["evidence_digest"] = point["proofs"][0]["evidence_digest"] = digest(PDF)
    parsed = validate_model_output(
        value, site_url=ORIGIN, semantic_profile=SEMANTIC_PROFILE
    )
    verify_evidence(
        parsed,
        collected(
            Document(
                ORIGIN + "report.pdf",
                200,
                digest(PDF),
                "",
                (),
                content_type="application/pdf",
                body=PDF,
            )
        ),
    )


@pytest.mark.parametrize("change", ["policy", "label", "budget", "examples"])
def test_feedback_cannot_cross_policy_expand_labels_or_exceed_budgets(
    change: str,
) -> None:
    value = deepcopy(feedback())
    if change == "policy":
        value["policy_ref"] = digest(b"another-policy")
    elif change == "label":
        value["examples"][0]["correct_labels"] = ["FORCE_SUITABLE"]
    elif change == "budget":
        value["examples"][0]["input"]["excerpt"] = "é" * 20000
    else:
        value["examples"] = value["examples"] * 5
    with pytest.raises(research.ResearchError):
        collected().model_input(ORIGIN, quality_feedback=value)
