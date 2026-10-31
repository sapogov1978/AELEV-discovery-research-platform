"""Paired, scope-specific admission checks; model scores are not truth labels."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .relevance_profile import validate


def compare(
    records: list[dict[str, Any]],
    baseline: list[dict[str, Any]],
    candidate: list[dict[str, Any]],
) -> dict[str, Any]:
    held = {row["decision_id"]: row for row in records if row["split"] == "HOLDOUT"}
    if not held or len(held) != len(baseline) or len(held) != len(candidate):
        raise ValueError("ASC_TRAINING_PAIRED_HOLDOUT_MISMATCH")

    def index(values: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        indexed = {row["decision_id"]: row for row in values}
        if set(indexed) != set(held) or len(indexed) != len(values):
            raise ValueError("ASC_TRAINING_PAIRED_HOLDOUT_MISMATCH")
        for row in indexed.values():
            _, errors = validate(
                {
                    "matches_policy": row.get("matches_policy"),
                    "relevance_score": row.get("relevance_score"),
                }
            )
            if errors:
                raise ValueError("ASC_TRAINING_HOLDOUT_ANSWER_INVALID")
        return indexed

    old, new = index(baseline), index(candidate)
    scopes: dict[tuple[str, str], list[str]] = defaultdict(list)
    for key, row in held.items():
        scopes[row["profile_ref"], row["language"]].append(key)
    admitted: list[dict[str, Any]] = []
    improvements = 0
    for (profile, language), keys in sorted(scopes.items()):
        expected = {key: held[key]["label"] == "SUBJECT_MATCH" for key in keys}
        enough = all(
            len(
                {
                    held[key]["source_family_id"]
                    for key in keys
                    if expected[key] == label
                }
            )
            >= 3
            for label in (True, False)
        )
        errors_old = sum(old[key]["matches_policy"] != expected[key] for key in keys)
        errors_new = sum(new[key]["matches_policy"] != expected[key] for key in keys)
        class_regression = any(
            sum(
                new[key]["matches_policy"] != label
                for key in keys
                if expected[key] == label
            )
            > sum(
                old[key]["matches_policy"] != label
                for key in keys
                if expected[key] == label
            )
            for label in (True, False)
        )
        route_coverage = all(
            len(
                {
                    held[key]["source_family_id"]
                    for key in keys
                    if expected[key] == label
                    and (
                        new[key]["relevance_score"] > 85
                        if label
                        else new[key]["relevance_score"] < 60
                    )
                }
            )
            >= 3
            for label in (True, False)
        )
        # Each potentially automatic route needs both classes and zero observed
        # errors on this fresh paired holdout. This is evidence, not a probability.
        routing_errors = sum(
            (new[key]["relevance_score"] > 85 and not expected[key])
            or (new[key]["relevance_score"] < 60 and expected[key])
            for key in keys
        )
        if (
            not enough
            or not route_coverage
            or class_regression
            or errors_new > errors_old
            or routing_errors
        ):
            return {
                "improved": False,
                "scopes": [],
                "reason": "ASC_TRAINING_QUALITY_NOT_IMPROVED",
            }
        improvements += errors_old - errors_new
        admitted.append(
            {
                "profile_ref": profile,
                "language": language,
                "holdout_count": len(keys),
                "baseline_errors": errors_old,
                "candidate_errors": errors_new,
            }
        )
    return {
        "improved": improvements > 0,
        "scopes": admitted if improvements else [],
        "reason": (
            "ASC_TRAINING_QUALITY_IMPROVED"
            if improvements
            else "ASC_TRAINING_QUALITY_NOT_IMPROVED"
        ),
    }
