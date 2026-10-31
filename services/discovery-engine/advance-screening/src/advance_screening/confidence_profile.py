"""Explicitly approved stand heuristic, not calibrated model admission."""

from __future__ import annotations

from typing import Any, cast

from .binary_profile import TASK

SYSTEM = TASK + """\
Return exactly one JSON object with matches_policy (boolean) and confidence
(integer from 0 to 100). Confidence is your self-assessed certainty in this
binary prediction, NOT a measured probability or accuracy. Lower it when the
material is insufficient, ambiguous or contradictory. Technical placeholders
are not evidence that the underlying site's subject is irrelevant. Do not
invent supporting pages. No third class, explanation, or reasoning trace.
"""
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "matches_policy": {"type": "boolean"},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
    },
    "required": ["matches_policy", "confidence"],
    "additionalProperties": False,
}
POLICY: dict[str, Any] = {
    "version": "STAND_SELF_ASSESSMENT_V1",
    "confidence_kind": "MODEL_SELF_ASSESSMENT_UNCALIBRATED",
    "accept_min": 90,
    "reject_min": 95,
    "reject_min_added_characters": 1000,
    "quality_admitted": False,
}


def validate(response: object) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(response, dict):
        return {}, ["BINARY_RESPONSE_NOT_OBJECT"]
    value = cast(dict[str, Any], response)
    if set(value) != {"matches_policy", "confidence"}:
        return value, ["BINARY_RESPONSE_FIELDS_INVALID"]
    if type(value["matches_policy"]) is not bool:
        return value, ["BINARY_RESPONSE_NOT_BOOLEAN"]
    confidence = value["confidence"]
    if type(confidence) is not int or not 0 <= confidence <= 100:
        return value, ["MODEL_SELF_ASSESSMENT_INVALID"]
    return value, []


def rejection_material_usable(material: dict[str, Any], minimum: int) -> bool:
    collection = material["collection"]
    return bool(
        collection.get("added_pages", 0) >= 1
        and collection.get("added_characters", 0) >= minimum
        and all(200 <= attempt["status"] < 300 for attempt in collection["attempts"])
    )


def route(answer: dict[str, Any], material: dict[str, Any]) -> tuple[str, str]:
    """Route only validated answers, with an independent negative-input guard."""
    _, errors = validate(answer)
    if errors:
        raise ValueError("ASC_QWEN_BINARY_ANSWER_INVALID")
    confidence = answer["confidence"]
    if answer["matches_policy"]:
        if confidence >= POLICY["accept_min"]:
            return "ACCEPT", "QWEN_STAND_SELF_ASSESSMENT_ACCEPT"
        return "REVIEW", "QWEN_SELF_ASSESSMENT_BELOW_THRESHOLD"
    if not rejection_material_usable(material, POLICY["reject_min_added_characters"]):
        return "REVIEW", "QWEN_MATERIAL_INSUFFICIENT_FOR_REJECT"
    if confidence >= POLICY["reject_min"]:
        return "REJECT", "QWEN_STAND_SELF_ASSESSMENT_REJECT"
    return "REVIEW", "QWEN_SELF_ASSESSMENT_BELOW_THRESHOLD"
