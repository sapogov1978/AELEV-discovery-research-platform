"""Pure context selection, not source approval, model quality or a current verdict."""

from __future__ import annotations

import copy
from typing import Any, cast

import pytest

from deep_screening.quality_feedback import (
    MAX_CONTEXT_BYTES,
    build_feedback_context,
    clean_record,
    encoded,
)

POLICY = "sha256:" + "a" * 64
HINT = "current observed signal"


def record(
    number: int, labels: list[str], reason: str = HINT, *, large: bool = False
) -> dict[str, Any]:
    return {
        "case_id": f"00000000-0000-4000-8000-{number:012x}",
        "policy_ref": POLICY,
        "job_id": "synthetic-own-job",
        "input": {
            "url": "https://source.example/" + ("界" * 4000 if large else ""),
            "material_digest": "sha256:" + "b" * 64,
            "excerpt": "x" * 6000 if large else "Supplied observation.",
        },
        "correct_labels": labels,
        "reason": (reason + "界" * 1290) if large else reason,
    }


def examples(context: dict[str, object] | None) -> list[dict[str, Any]]:
    assert context is not None
    assert set(context) == {"schema_version", "policy_ref", "examples"}
    assert context["schema_version"] == 1 and context["policy_ref"] == POLICY
    assert len(encoded(context)) <= MAX_CONTEXT_BYTES
    result = cast(list[dict[str, Any]], context["examples"])
    assert len(result) <= 4
    assert all(
        set(row) == {"case_id", "input", "correct_labels", "reason"} for row in result
    )
    return result


def test_low_overlap_positive_is_not_starved_by_fifteen_negative_examples() -> None:
    negatives = [record(i, ["UNSUITABLE", "REVIEW"]) for i in range(1, 16)]
    positive = record(99, ["SUITABLE"], "Approved independent control")
    selected = examples(build_feedback_context(POLICY, HINT, negatives + [positive]))
    assert [row["case_id"] for row in selected] == [
        negatives[0]["case_id"],
        negatives[1]["case_id"],
        negatives[2]["case_id"],
        positive["case_id"],
    ]  # Emission preserves the old relevance/ID order, not positive-first.
    assert selected[-1]["correct_labels"] == ["SUITABLE"]


def test_both_reservations_survive_high_overlap_uncertain_examples() -> None:
    uncertain = [record(i, ["SUITABLE", "REVIEW"]) for i in range(1, 7)]
    positive = record(20, ["SUITABLE"], "current observed")
    nonpositive = record(30, ["REVIEW"], "Insufficient evidence")
    selected = examples(
        build_feedback_context(POLICY, HINT, uncertain + [positive, nonpositive])
    )
    assert [row["case_id"] for row in selected] == [
        uncertain[0]["case_id"],
        uncertain[1]["case_id"],
        positive["case_id"],
        nonpositive["case_id"],
    ]
    assert selected[-1]["correct_labels"] == ["REVIEW"]  # Never rewritten.


@pytest.mark.parametrize(
    "labels", [["UNSUITABLE"], ["REVIEW"], ["SUITABLE"], ["SUITABLE", "REVIEW"]]
)
def test_single_class_keeps_original_global_relevance_and_id_order(
    labels: list[str],
) -> None:
    values = [record(i, list(labels)) for i in range(1, 7)]
    selected = examples(build_feedback_context(POLICY, HINT, values[::-1]))
    assert [row["case_id"] for row in selected] == [
        row["case_id"] for row in values[:4]
    ]


@pytest.mark.parametrize("singleton", [["SUITABLE"], ["REVIEW"]])
def test_missing_other_class_does_not_create_a_new_reservation(
    singleton: list[str],
) -> None:
    uncertain = [record(i, ["SUITABLE", "REVIEW"]) for i in range(1, 5)]
    lower = record(99, singleton, "Lower overlap")
    selected = examples(build_feedback_context(POLICY, HINT, [lower, *uncertain]))
    assert [row["case_id"] for row in selected] == [row["case_id"] for row in uncertain]


def test_stable_ids_and_no_mutation_or_duplicate_examples() -> None:
    values = [
        record(3, ["REVIEW"]),
        record(2, ["SUITABLE", "REVIEW"]),
        record(1, ["SUITABLE"]),
        record(4, ["UNSUITABLE"]),
    ]
    before = copy.deepcopy(values)
    first = build_feedback_context(POLICY, HINT, values)
    selected = examples(first)
    assert len({row["case_id"] for row in selected}) == len(selected)
    assert values == before
    assert encoded(first) == encoded(build_feedback_context(POLICY, HINT, values[::-1]))
    assert [row["correct_labels"] for row in selected] == [
        ["SUITABLE"],
        ["SUITABLE", "REVIEW"],
        ["REVIEW"],
        ["UNSUITABLE"],
    ]


def test_valid_multibyte_pair_can_exceed_cap_without_truncation() -> None:
    positive = record(1, ["SUITABLE"], large=True)
    negative = record(2, ["UNSUITABLE", "REVIEW"], large=True)
    for value in (positive, negative):
        clean_record(value)  # Valid producer bounds, not an impossible huge record.
    pair = {
        "schema_version": 1,
        "policy_ref": POLICY,
        "examples": [
            {key: row[key] for key in ("case_id", "input", "correct_labels", "reason")}
            for row in (positive, negative)
        ],
    }
    assert len(encoded(pair).decode()) < MAX_CONTEXT_BYTES < len(encoded(pair))
    selected = examples(build_feedback_context(POLICY, HINT, [negative, positive]))
    assert len(selected) == 1 and selected[0]["case_id"] == positive["case_id"]
    assert selected[0]["input"] == positive["input"]
    assert selected[0]["reason"] == positive["reason"]


def test_best_nonpositive_that_fits_is_reserved_when_best_pair_cannot_fit() -> None:
    positive = record(20, ["SUITABLE"], large=True)
    large_negative = record(1, ["UNSUITABLE"], large=True)
    fitting_negative = record(30, ["UNSUITABLE", "REVIEW"], "A concise correction")
    selected = examples(
        build_feedback_context(
            POLICY, HINT, [large_negative, fitting_negative, positive]
        )
    )
    assert [row["case_id"] for row in selected] == [
        positive["case_id"],
        fitting_negative["case_id"],
    ]


def test_empty_corpus_does_not_create_context() -> None:
    assert build_feedback_context(POLICY, HINT, []) is None
