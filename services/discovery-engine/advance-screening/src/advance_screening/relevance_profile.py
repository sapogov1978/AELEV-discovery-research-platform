"""Stand-only positive-relevance score; never calibrated accuracy or training labels."""

from typing import Any, cast

from .binary_profile import TASK
from .confidence_profile import rejection_material_usable

SYSTEM = TASK + """\
Return exactly one JSON object with matches_policy (boolean) and relevance_score
(integer 0..100). The score measures POSITIVE relevance to the policy: 0 means
clearly irrelevant and 100 clearly relevant. It is NOT certainty in the chosen
boolean answer, NOT a measured probability or accuracy. Above 85 matches_policy
must be true; below 60 it must be false. Scores 60..85 inclusive require human
review; either binary prediction is permitted in that interval. Use that interval
for insufficient, ambiguous or contradictory evidence. A relevant section or page
is sufficient for a positive site prediction. Technical placeholders are not
evidence that the underlying site's subject is irrelevant. Never invent pages.
No explanation or reasoning trace.
"""
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "matches_policy": {"type": "boolean"},
        "relevance_score": {"type": "integer", "minimum": 0, "maximum": 100},
    },
    "required": ["matches_policy", "relevance_score"],
    "additionalProperties": False,
}
POLICY: dict[str, Any] = {
    "version": "STAND_POSITIVE_RELEVANCE_V1",
    "score_kind": "MODEL_POSITIVE_RELEVANCE_UNCALIBRATED",
    "accept_above": 85,
    "reject_below": 60,
    "reject_min_added_characters": 1000,
    "quality_admitted": False,
}
ADMITTED_POLICY: dict[str, Any] = {
    **POLICY,
    "version": "ADMITTED_POSITIVE_RELEVANCE_V1",
    "quality_admitted": True,
}


def validate(response: object) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(response, dict):
        return {}, ["BINARY_RESPONSE_NOT_OBJECT"]
    value = cast(dict[str, Any], response)
    if set(value) != {"matches_policy", "relevance_score"}:
        return value, ["BINARY_RESPONSE_FIELDS_INVALID"]
    if type(value["matches_policy"]) is not bool:
        return value, ["BINARY_RESPONSE_NOT_BOOLEAN"]
    score = value["relevance_score"]
    if type(score) is not int or not 0 <= score <= 100:
        return value, ["MODEL_RELEVANCE_SCORE_INVALID"]
    if (score > POLICY["accept_above"] and not value["matches_policy"]) or (
        score < POLICY["reject_below"] and value["matches_policy"]
    ):
        return value, ["BINARY_RESPONSE_SCORE_CONFLICT"]
    return value, []


def route(answer: dict[str, Any], material: dict[str, Any]) -> tuple[str, str]:
    _, errors = validate(answer)
    if errors:
        raise ValueError("ASC_QWEN_BINARY_ANSWER_INVALID")
    score = answer["relevance_score"]
    if score > POLICY["accept_above"]:
        return "ACCEPT", "QWEN_STAND_RELEVANCE_ACCEPT"
    if score >= POLICY["reject_below"]:
        return "REVIEW", "QWEN_RELEVANCE_OPERATOR_BAND"
    if not material["collection"].get("attempts") or not rejection_material_usable(
        material, POLICY["reject_min_added_characters"]
    ):
        return "REVIEW", "QWEN_MATERIAL_INSUFFICIENT_FOR_REJECT"
    return "REJECT", "QWEN_STAND_RELEVANCE_REJECT"
