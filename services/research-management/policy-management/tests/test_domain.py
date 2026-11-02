from __future__ import annotations

import pytest
from pydantic import ValidationError

from policy_management.domain import PolicyDefinition, PolicyDraft, sha256


def definition(**overrides: object) -> dict[str, object]:
    return {
        "title": "Public research information",
        "description": "Public information relevant to the declared research scope.",
        "source_language": "en",
        "positive_terms": ["climate observatory", "research institute"],
        "negative_terms": ["casino", "religious congregation"],
        "target_actions": ["review a public document", "read a research report"],
        **overrides,
    }


def test_policy_identity_is_stable_and_translation_units_are_derived() -> None:
    policy = PolicyDefinition.model_validate(definition(source_language="EN"))
    assert sha256(policy.canonical_bytes()) == sha256(policy.canonical_bytes())
    assert policy.source_language == "en"
    assert policy.line_paths == [
        "/title",
        "/description",
        "/positive_terms/0",
        "/positive_terms/1",
        "/negative_terms/0",
        "/negative_terms/1",
        "/target_actions/0",
        "/target_actions/1",
    ]
    assert policy.lines[2:] == [
        "climate observatory",
        "research institute",
        "casino",
        "religious congregation",
        "review a public document",
        "read a research report",
    ]
    raw = policy.canonical_bytes()
    for removed in (
        b"policy_key",
        b"content",
        b"line_paths",
        b"lines",
        b"subject_profile",
        b"excluded_topics",
        b"similarity_bps",
        b"model_ref",
    ):
        assert removed not in raw


def test_policy_definition_requires_symmetric_disjoint_terms() -> None:
    overrides: tuple[dict[str, object], ...] = (
        {"positive_terms": []},
        {"negative_terms": []},
        {"negative_terms": ["climate observatory"]},
        {"positive_terms": ["climate observatory", "climate observatory"]},
        {"target_actions": []},
        {"target_actions": ["read an API", "read an API"]},
    )
    for override in overrides:
        with pytest.raises(ValidationError):
            PolicyDefinition.model_validate(definition(**override))


@pytest.mark.parametrize("language", ["english", "ru"])
def test_policy_draft_rejects_non_english_source(language: str) -> None:
    with pytest.raises(ValidationError):
        PolicyDraft.model_validate({"definition": definition(source_language=language)})


def test_policy_draft_rejects_removed_technical_fields() -> None:
    removed: tuple[tuple[str, object], ...] = (
        ("policy_key", "crawler-exploration"),
        ("content_schema", "legacy"),
        ("content", {}),
        ("minimum_subject_similarity_bps", 10000),
        ("excluded_topic_similarity_bps", 10000),
    )
    for field, value in removed:
        payload = definition()
        payload[field] = value
        with pytest.raises(ValidationError):
            PolicyDraft.model_validate({"definition": payload})
