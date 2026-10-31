"""Site-level leakage barriers for the owner's future LoRA training data."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

import pytest
from runtime_fixtures import context

from advance_screening.events import digest
from advance_screening.handoff import site_identity
from advance_screening.model_input import model_request
from advance_screening.training_corpus import TrainingBlocked, build_corpus, join_near


def records() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index in range(6):
        body = " ".join(f"document{index}word{word}" for word in range(40))
        request = model_request(context(body=body))
        site_id, site_url = site_identity(f"https://site{index}.example/path")
        result.append(
            {
                "label_owner": "advance-screening",
                "decision_id": f"decision{index}",
                "job_id": f"job{index}",
                "site_id": site_id,
                "site_url": site_url,
                "label": "SUBJECT_MATCH" if index < 3 else "SUBJECT_MISMATCH",
                "profile_ref": request["profile"]["digest"],
                "language": "en",
                "request": request,
                "content_digest": digest(body.encode()),
                "recorded_at": f"2026-10-{index + 1:02}T00:00:00+00:00",
            }
        )
    return result


def test_exact_prefix_join_matches_full_pairwise_components() -> None:
    values = [
        set(items)
        for size in range(1, 9)
        for items in combinations([str(index) for index in range(8)], size)
    ]
    values += [set(values[-1]), set()]

    def components(fast: bool) -> list[list[int]]:
        parents = list(range(len(values)))

        def root(index: int) -> int:
            while parents[index] != index:
                index = parents[index]
            return index

        def join(left: int, right: int) -> None:
            parents[root(left)] = root(right)

        if fast:
            join_near(values, join, root, lambda: None)
        else:
            for left, right in combinations(range(len(values)), 2):
                union = values[left] | values[right]
                if union and len(values[left] & values[right]) * 5 >= len(union) * 4:
                    join(left, right)
        groups: dict[int, list[int]] = {}
        for index in range(len(values)):
            groups.setdefault(root(index), []).append(index)
        return sorted(groups.values())

    assert components(True) == components(False)


def test_full_500_site_batch_does_not_hit_obsolete_small_corpus_limit() -> None:
    template = records()[0]
    source: list[dict[str, Any]] = []
    for index in range(500):
        row = deepcopy(template)
        body = " ".join(f"r{index}word{word}" for word in range(1000))[:8000]
        row.update(
            decision_id=f"batch-{index}",
            job_id=f"batch-{index}",
            label="SUBJECT_MATCH" if index < 250 else "SUBJECT_MISMATCH",
            content_digest=digest(body.encode()),
            recorded_at=(
                datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index)
            ).isoformat(),
        )
        row["site_id"], row["site_url"] = site_identity(
            f"https://batch{index}.example/"
        )
        row["request"]["document"]["text"] = body
        source.append(row)
    grouped = build_corpus(source, lambda: None)
    assert grouped["family_count"] == 500
    assert grouped["near_duplicate_strategy"]["shingle_count"] > 200_000
    assert grouped["near_duplicate_strategy"]["candidate_comparisons"] == 0


def test_different_material_of_one_site_cannot_cross_splits() -> None:
    source = records()
    another = deepcopy(source[0])
    another.update(decision_id="new-decision", job_id="another-job")
    body = " ".join(f"unrelatedtoken{index}" for index in range(40))
    another["request"]["document"]["text"] = body
    another["content_digest"] = digest(body.encode())
    grouped = build_corpus([*source, another], lambda: None)
    same = [row for row in grouped["records"] if row["site_id"] == another["site_id"]]
    assert len(same) == 2
    assert len({row["source_family_id"] for row in same}) == 1
    assert len({row["split"] for row in same}) == 1
    assert grouped["family_count"] == 6
    assert grouped["split_strategy"].endswith("site-document-template-components-v6")


def test_site_grouping_also_applies_across_policy_scopes() -> None:
    source = records()
    other_policy = deepcopy(source)
    for index, row in enumerate(other_policy):
        row["decision_id"] += "-new-policy"
        row["profile_ref"] = digest(b"another policy")
        body = " ".join(f"newpolicy{index}token{word}" for word in range(40))
        row["request"]["document"]["text"] = body
        row["content_digest"] = digest(body.encode())
    grouped = build_corpus([*source, *other_policy], lambda: None)
    for site in {row["site_id"] for row in source}:
        same = [row for row in grouped["records"] if row["site_id"] == site]
        assert len(same) == 2
        assert len({row["source_family_id"] for row in same}) == 1
        assert len({row["split"] for row in same}) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"site_url": None},
        {"site_url": 123},
        {"site_url": "https://@site0.example/"},
        {"site_url": "https://site0.example/path"},
        {"site_url": "https://other.example/"},
        {"site_id": digest(b"wrong")},
    ],
)
def test_missing_or_unverified_site_identity_blocks_training(
    change: dict[str, Any],
) -> None:
    source = records()
    source[0].update(change)
    with pytest.raises(TrainingBlocked, match="SITE_IDENTITY_INVALID"):
        build_corpus(source, lambda: None)


def test_old_frozen_corpus_is_not_silently_regrouped() -> None:
    source = records()
    del source[0]["site_id"]
    del source[0]["site_url"]
    with pytest.raises(TrainingBlocked, match="SITE_IDENTITY_INVALID"):
        build_corpus(source, lambda: None)


def test_page_count_cannot_manufacture_independent_sites() -> None:
    source = records()
    for row in source[:3]:
        row["site_id"], row["site_url"] = site_identity("https://one.example/")
    with pytest.raises(TrainingBlocked, match="NEEDS_INDEPENDENT_CLASSES"):
        build_corpus(source, lambda: None)
