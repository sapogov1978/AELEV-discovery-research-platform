"""Routing boundaries and strict types; these are not model quality labels."""

from typing import Any

import pytest

from advance_screening.confidence_profile import route, validate


def material(*, added: int = 1000, pages: int = 1, status: int = 200) -> dict[str, Any]:
    return {
        "collection": {
            "added_pages": pages,
            "added_characters": added,
            "attempts": [{"status": status}],
        }
    }


@pytest.mark.parametrize(
    ("match", "confidence", "outcome"),
    [
        (True, 0, "REVIEW"),
        (True, 89, "REVIEW"),
        (True, 90, "ACCEPT"),
        (True, 100, "ACCEPT"),
        (False, 94, "REVIEW"),
        (False, 95, "REJECT"),
        (False, 100, "REJECT"),
    ],
)
def test_thresholds(match: bool, confidence: int, outcome: str) -> None:
    assert (
        route({"matches_policy": match, "confidence": confidence}, material())[0]
        == outcome
    )


@pytest.mark.parametrize(
    "incoming",
    [
        material(added=0, pages=0),
        material(added=999),
        material(pages=0),
        material(status=503),
        material(status=403),
        material(status=302),
    ],
)
def test_high_negative_self_assessment_does_not_override_bad_collection(
    incoming: dict[str, Any],
) -> None:
    assert route({"matches_policy": False, "confidence": 100}, incoming) == (
        "REVIEW",
        "QWEN_MATERIAL_INSUFFICIENT_FOR_REJECT",
    )


@pytest.mark.parametrize("confidence", [-1, 101, True, None, "95", 95.0])
def test_confidence_is_an_integer_not_boolean_or_probability(confidence: Any) -> None:
    assert validate({"matches_policy": True, "confidence": confidence})[1]


def test_confidence_is_required_and_not_a_third_class() -> None:
    for answer in (
        {"matches_policy": True},
        {"matches_policy": "REVIEW", "confidence": 95},
        {"matches_policy": True, "confidence": 95, "explanation": "x"},
    ):
        assert validate(answer)[1]
