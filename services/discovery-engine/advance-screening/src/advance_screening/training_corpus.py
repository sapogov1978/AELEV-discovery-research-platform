"""Deterministic document families and an unopened candidate HOLDOUT."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

from .events import digest, encode
from .handoff import site_identity
from .model_input import normalize_search_text
from .training_protocol import LABELS


class TrainingBlocked(ValueError):
    pass


def join_near(
    shingles: list[set[str]],
    join: Callable[[int, int], None],
    root: Callable[[int], int],
    heartbeat: Callable[[], None],
) -> int:
    """Exact 80% Jaccard join with a lossless ordered-prefix candidate filter."""
    frequency: Counter[str] = Counter()
    for grams in shingles:
        frequency.update(grams)
    postings: dict[str, int | list[int]] = {}
    comparisons = 0
    for index in sorted(
        range(len(shingles)), key=lambda item: (len(shingles[item]), item)
    ):
        grams = shingles[index]
        if not grams:
            heartbeat()
            continue
        # Above 80% Jaccard, the first shared token in a common order must be
        # within n-ceil(0.8*n)+1 positions of BOTH sets. Otherwise their maximum
        # possible overlap is already too small. No approximate hashes/LSH.
        size = len(grams) - (4 * len(grams) + 4) // 5 + 1
        prefix = sorted(grams, key=lambda gram: (frequency[gram], gram))[:size]
        candidates: set[int] = set()
        for gram in prefix:
            previous = postings.get(gram)
            if isinstance(previous, int):
                candidates.add(previous)
            elif previous is not None:
                candidates.update(previous)
        for candidate in sorted(candidates):
            other = shingles[candidate]
            if root(index) == root(candidate) or len(other) * 5 < len(grams) * 4:
                continue
            comparisons += 1
            if comparisons > 2_000_000:
                raise TrainingBlocked("ASC_TRAINING_FAMILY_COMPARISON_LIMIT")
            overlap = len(grams & other)
            if overlap * 9 >= 4 * (len(grams) + len(other)):
                join(index, candidate)
            heartbeat()
        for gram in prefix:
            previous = postings.get(gram)
            if previous is None:
                postings[gram] = index
            elif isinstance(previous, int):
                postings[gram] = [previous, index]
            else:
                previous.append(index)
        heartbeat()
    return comparisons


def build_corpus(
    records: list[dict[str, Any]], heartbeat: Callable[[], None]
) -> dict[str, Any]:
    if not records:
        raise TrainingBlocked("ASC_TRAINING_NO_LABELS")
    if any(row.get("label_owner") != "advance-screening" for row in records):
        raise TrainingBlocked("ASC_TRAINING_FOREIGN_LABEL_OWNER")
    parent = list(range(len(records)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def join(left: int, right: int) -> None:
        parent[root(right)] = root(left)

    exact: dict[str, int] = {}
    shingles: list[set[str]] = []
    shingle_count = 0
    for index, record in enumerate(records):
        try:
            if not isinstance(record.get("site_url"), str):
                raise ValueError("site URL missing")
            site_id, site_url = site_identity(record["site_url"])
            if site_id != record["site_id"] or site_url != record["site_url"]:
                raise ValueError("site identity mismatch")
        except (KeyError, TypeError, ValueError, UnicodeError) as error:
            raise TrainingBlocked("ASC_TRAINING_SITE_IDENTITY_INVALID") from error
        body = normalize_search_text(record["request"]["document"]["text"])
        request_key = digest(encode([record["profile_ref"], body]))
        previous = exact.get("request:" + request_key)
        if previous is not None and records[previous]["label"] != record["label"]:
            raise TrainingBlocked("ASC_TRAINING_CONFLICTING_LABELS")
        for key in (
            "site:" + site_id,
            "request:" + request_key,
            "content:" + record["content_digest"],
        ):
            if key in exact:
                join(index, exact[key])
            else:
                exact[key] = index
        words = re.findall(r"[^\W_]+", body, re.UNICODE)
        grams = {
            " ".join(words[offset : offset + 5]) for offset in range(len(words) - 4)
        }
        shingle_count += len(grams)
        if shingle_count > 2_000_000:
            raise TrainingBlocked("ASC_TRAINING_FAMILY_COMPARISON_LIMIT")
        shingles.append(grams)
        heartbeat()
    comparisons = join_near(shingles, join, root, heartbeat)
    components: defaultdict[int, list[int]] = defaultdict(list)
    for index in range(len(records)):
        components[root(index)].append(index)
    families: dict[str, list[int]] = {
        digest(
            encode(sorted(records[index]["decision_id"] for index in indices))
        ): indices
        for indices in components.values()
    }
    scopes: defaultdict[tuple[str, str, str], set[str]] = defaultdict(set)
    times: dict[str, str] = {}
    for family, indices in families.items():
        times[family] = max(records[index]["recorded_at"] for index in indices)
        for index in indices:
            row = records[index]
            scopes[(row["profile_ref"], row["language"], row["label"])].add(family)
    profiles = {(row["profile_ref"], row["language"]) for row in records}
    if any(
        len(scopes[(profile, language, label)]) < 3
        for profile, language in profiles
        for label in LABELS
    ):
        raise TrainingBlocked("ASC_TRAINING_NEEDS_INDEPENDENT_CLASSES")
    splits: dict[str, str] = {}
    for _scope, members in sorted(
        scopes.items(), key=lambda item: (len(item[1]), item[0])
    ):
        for split in ("HOLDOUT", "VALIDATION", "TRAIN"):
            if any(splits.get(family) == split for family in members):
                continue
            available = sorted(
                (family for family in members if family not in splits),
                key=lambda family: (times[family], family),
            )
            if not available:
                raise TrainingBlocked("ASC_TRAINING_SPLIT_CLASS_COVERAGE")
            splits[available[0] if split == "TRAIN" else available[-1]] = split
    by_index = {
        index: family for family, indices in families.items() for index in indices
    }
    result = [
        {
            **row,
            "source_family_id": by_index[index],
            "split": splits.get(by_index[index], "TRAIN"),
        }
        for index, row in enumerate(records)
    ]
    return {
        "label_owner": "advance-screening",
        "schema_version": "4.0.0",
        "split_strategy": (
            "chronological-label-stratified-site-document-template-components-v6"
        ),
        "near_duplicate_strategy": {
            "algorithm": "normalized-word-5gram-jaccard-v1",
            "minimum_similarity_bps": 8000,
            "component_rule": "transitive-undirected",
            "candidate_rule": "exact-frequency-ordered-prefix-v1",
            "shingle_count": shingle_count,
            "candidate_comparisons": comparisons,
        },
        "records": result,
        "family_count": len(families),
    }
