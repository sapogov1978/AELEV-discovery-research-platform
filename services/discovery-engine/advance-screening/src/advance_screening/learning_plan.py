"""Freeze service-local labels and fresh site families before native learning."""

from __future__ import annotations

import copy
import math
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from .events import encode
from .relevance_profile import SYSTEM
from .training_corpus import TrainingBlocked, build_corpus
from .training_protocol import OWNER, PROFILE, TrainingProfile, validate_plan


def plan(
    job: dict[str, Any],
    baseline: dict[str, Any],
    seen_sites: set[str],
    heartbeat: Callable[[], None],
    *,
    validation_confirmed: bool,
    profile: TrainingProfile = PROFILE,
) -> dict[str, Any]:
    corpus = build_corpus(job["corpus"]["records"], heartbeat)
    records = corpus["records"]
    families: dict[str, list[dict[str, Any]]] = defaultdict(list)
    scopes: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    times: dict[str, str] = {}
    for row in records:
        family = row["source_family_id"]
        families[family].append(row)
        scopes[row["profile_ref"], row["language"], row["label"]].add(family)
        times[family] = max(times.get(family, ""), row["recorded_at"])
    for members in families.values():
        labels: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in members:
            labels[row["profile_ref"], row["language"]].add(row["label"])
        if any(len(values) != 1 for values in labels.values()):
            raise TrainingBlocked("ASC_TRAINING_CONFLICTING_SITE_LABELS")
    assigned: dict[str, str] = {}
    ordered = sorted(
        scopes.values(), key=lambda members: (len(members), sorted(members))
    )
    for split in ("HOLDOUT", "VALIDATION", "TRAIN"):
        for members in ordered:
            target = 3 if split == "TRAIN" else max(3, math.ceil(len(members) / 5))
            needed = target - sum(assigned.get(family) == split for family in members)
            available = sorted(
                (
                    family
                    for family in members
                    if family not in assigned
                    and (
                        split != "HOLDOUT"
                        or not any(
                            row["site_id"].removeprefix("sha256:") in seen_sites
                            for row in families[family]
                        )
                    )
                ),
                key=lambda family: (times[family], family),
                reverse=split != "TRAIN",
            )
            if len(available) < needed:
                raise TrainingBlocked("ASC_TRAINING_NEEDS_FRESH_INDEPENDENT_CLASSES")
            for family in available[: max(0, needed)]:
                assigned[family] = split
    prepared: list[dict[str, Any]] = []
    for original in records:
        request = original["request"]
        messages = original.get("training_messages")
        if messages is None:
            messages = [
                {"role": "system", "content": SYSTEM},
                {
                    "role": "user",
                    "content": encode(
                        {
                            "unit": "SITE",
                            "policy": request["profile"],
                            "site_url": original["site_url"],
                            "coverage": {"kind": "OPERATOR_LABELED_SNAPSHOT"},
                            "documents": [
                                {
                                    "url": original["site_url"],
                                    "text": request["document"]["text"],
                                }
                            ],
                        }
                    ).decode(),
                },
            ]
        prepared.append(
            {
                **{
                    key: original[key]
                    for key in (
                        "label_owner",
                        "decision_id",
                        "site_id",
                        "source_family_id",
                        "label",
                        "profile_ref",
                        "language",
                    )
                },
                "split": assigned.get(original["source_family_id"], "TRAIN"),
                "site_id": original["site_id"].removeprefix("sha256:"),
                "source_family_id": original["source_family_id"].removeprefix(
                    "sha256:"
                ),
                "messages": copy.deepcopy(messages),
            }
        )
    return validate_plan(
        {
            "owner": OWNER,
            "schema_version": 1,
            "job_id": job["job_id"],
            "profile": copy.deepcopy(profile),
            "records": prepared,
            "corpus_digest": job["corpus_digest"],
            "corpus_preparation": {
                key: value for key, value in corpus.items() if key != "records"
            },
            "baseline_digest": job["baseline_digest"],
            "baseline_release": baseline,
            "validation_confirmed": validation_confirmed,
        },
        profile=profile,
    )
