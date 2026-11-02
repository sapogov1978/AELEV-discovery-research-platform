from __future__ import annotations

from dataclasses import replace
from typing import cast

import pytest

from base_screening.handoff import ScreeningHandoffBuilder
from base_screening.policy import (
    ExplorationPolicy,
    ExtractedFeatures,
    PolicyValidationError,
    evaluate_policy,
    semantic_profile_from_definition,
    validate_policy_definition,
)


def _features(text: str) -> ExtractedFeatures:
    return ExtractedFeatures(
        extractor_version="test-v1",
        hostname_labels=("example", "com"),
        content_type="text/html",
        character_encoding="utf-8",
        encoding_source="test",
        declared_languages=("en",),
        detected_languages=("en",),
        language_confidence_bps=9_000,
        language_detector_version="test-language-v1",
        text_normalizer_version="test-normalizer-v1",
        semantic_status="NOT_CONFIGURED",
        semantic_profile_ref=None,
        semantic_error_code=None,
        machine_readable=False,
        truncated=False,
        title=text,
        metadata=(),
        headings=(),
        text_excerpt="",
        latest_content_date=None,
        content_age_years=None,
        last_change_interval_hours=None,
        unchanged_for_days=None,
    )


def _subject_definition() -> dict[str, object]:
    return {
        "name": "Research policy",
        "description": "",
        "default_action": "RECHECK",
        "subject_profile": {
            "source_language": "en",
            "subject_area": "research",
            "positive_terms": ["climate observatory", "biodiversity monitoring"],
            "excluded_terms": ["adult content"],
            "excluded_topics": ["gambling"],
            "minimum_subject_similarity_bps": 8_000,
            "excluded_topic_similarity_bps": 8_500,
        },
        "rules": [],
    }


def test_first_matching_literal_rule_selects_action() -> None:
    definition = {
        "name": "test",
        "description": "",
        "default_action": "RECHECK",
        "rules": [
            {
                "rule_id": "plumber-signals",
                "feature": "text",
                "operator": "contains_any",
                "values": ["plumber", "pipes"],
                "action": "SKIP",
                "reason_code": "POLICY_LOCAL_PLUMBER",
            }
        ],
    }

    decision = evaluate_policy(
        ExplorationPolicy("crawler-exploration", 2, definition),
        _features("Emergency plumber and pipes repair"),
    )

    assert decision.state == "SKIP"
    assert decision.reason_codes == ("POLICY_LOCAL_PLUMBER",)


def test_literal_matching_uses_unicode_casefold_normalization() -> None:
    definition = {
        "name": "Unicode policy",
        "description": "",
        "default_action": "RECHECK",
        "rules": [
            {
                "rule_id": "unicode-term",
                "feature": "text",
                "operator": "contains_any",
                "values": ["STRASSE"],
                "action": "EXPLORE",
                "reason_code": "POLICY_UNICODE_TERM",
            }
        ],
    }

    decision = evaluate_policy(
        ExplorationPolicy("unicode", 1, definition),
        _features("Straße"),
    )

    assert decision.state == "EXPLORE"


def test_policy_rejects_unknown_executable_condition() -> None:
    with pytest.raises(PolicyValidationError):
        validate_policy_definition(
            {
                "name": "unsafe",
                "description": "",
                "default_action": "RECHECK",
                "rules": [
                    {
                        "rule_id": "arbitrary-code",
                        "feature": "text",
                        "operator": "python_eval",
                        "values": ["True"],
                        "action": "EXPLORE",
                        "reason_code": "POLICY_UNSAFE",
                    }
                ],
            }
        )


def test_policy_rejects_model_configuration() -> None:
    definition = _subject_definition()
    subject = dict(cast(dict[str, object], definition["subject_profile"]))
    subject["model_ref"] = "forbidden-model"
    definition["subject_profile"] = subject
    with pytest.raises(PolicyValidationError):
        validate_policy_definition(definition)


def test_policy_rejects_a_service_owned_placeholder_policy() -> None:
    definition = _subject_definition()
    definition["placeholder_filter"] = {"phrases": ["domain is for sale"]}

    with pytest.raises(PolicyValidationError, match="placeholder_filter"):
        validate_policy_definition(definition)

    definition = _subject_definition()
    definition["supervised_classifier"] = {"model_ref": "forbidden-model"}
    with pytest.raises(PolicyValidationError):
        validate_policy_definition(definition)


def test_localized_literal_exclusion_is_rejected() -> None:
    features = replace(
        _features("adult content"),
        localization_status="READY",
        subject_cascade_status="LITERAL_EXCLUSION",
        literal_excluded_matches=("adult content",),
    )
    decision = evaluate_policy(
        ExplorationPolicy("subject", 2, _subject_definition()),
        features,
    )
    assert decision.state == "SKIP"
    assert decision.reason_codes == ("POLICY_LITERAL_EXCLUSION",)


def test_non_negative_site_is_forwarded_to_the_next_stage() -> None:
    features = replace(
        _features("Climate observatory publication"),
        localization_status="READY",
        subject_cascade_status="LITERAL_SUBJECT_MATCH",
        literal_subject_matches=("climate observatory",),
    )
    decision = evaluate_policy(
        ExplorationPolicy("subject", 2, _subject_definition()),
        features,
    )
    assert decision.state == "RECHECK"
    assert decision.reason_codes == ("POLICY_NEXT_STAGE_PENDING",)


def test_handoff_contains_policy_and_document_but_no_model_reference() -> None:
    profile = semantic_profile_from_definition(_subject_definition())
    assert profile is not None
    evidence = ScreeningHandoffBuilder().prepare(
        "Climate observatory publication",
        languages=("en",),
        profile=profile,
    )
    assert evidence.status == "DEFERRED"
    assert evidence.request_payload is not None
    assert evidence.request_payload["profile"] == profile.as_dict()
    assert "model_ref" not in str(evidence.request_payload)
