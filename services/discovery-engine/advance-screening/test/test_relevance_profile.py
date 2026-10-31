"""Positive score boundaries are software checks, not semantic quality evidence."""

from typing import Any

import pytest
from test_confidence_profile import material

from advance_screening.relevance_profile import route, validate


@pytest.mark.parametrize(
    ("match", "score", "outcome"),
    [
        (False, 0, "REJECT"),
        (False, 59, "REJECT"),
        (False, 60, "REVIEW"),
        (True, 60, "REVIEW"),
        (False, 85, "REVIEW"),
        (True, 85, "REVIEW"),
        (True, 86, "ACCEPT"),
        (True, 95, "ACCEPT"),
        (True, 100, "ACCEPT"),
    ],
)
def test_single_positive_score_scale(match: bool, score: int, outcome: str) -> None:
    assert (
        route({"matches_policy": match, "relevance_score": score}, material())[0]
        == outcome
    )


@pytest.mark.parametrize(
    "incoming",
    [
        material(added=0),
        material(added=999),
        material(pages=0),
        material(status=503),
        material(status=302),
        {"collection": {"added_pages": 1, "added_characters": 1000, "attempts": []}},
    ],
)
def test_low_score_cannot_replace_missing_material(incoming: dict[str, Any]) -> None:
    assert route({"matches_policy": False, "relevance_score": 0}, incoming) == (
        "REVIEW",
        "QWEN_MATERIAL_INSUFFICIENT_FOR_REJECT",
    )


@pytest.mark.parametrize("score", [-1, 101, True, None, "85", 85.0])
def test_invalid_score(score: Any) -> None:
    assert validate({"matches_policy": True, "relevance_score": score})[1]


@pytest.mark.parametrize(
    "answer",
    [
        {"matches_policy": True, "confidence": 95},
        {"matches_policy": "REVIEW", "relevance_score": 75},
        {"matches_policy": True, "relevance_score": 59},
        {"matches_policy": False, "relevance_score": 86},
        {"matches_policy": True, "relevance_score": 86, "comment": "x"},
    ],
)
def test_legacy_or_conflicting_answers_never_become_new_decisions(answer: Any) -> None:
    assert validate(answer)[1]
    with pytest.raises(ValueError, match="BINARY_ANSWER_INVALID"):
        route(answer, material())
