"""Private executor input checks; never select data or grant model admission."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, cast

from .training_protocol import PROFILE, TrainingProfile

MAX_REQUEST_BYTES = 32 * 1024**2


def read_request(
    payload: bytes, expected_sha256: str, *, profile: TrainingProfile = PROFILE
) -> dict[str, Any]:
    if (
        not 0 < len(payload) <= MAX_REQUEST_BYTES
        or hashlib.sha256(payload).hexdigest() != expected_sha256
    ):
        raise ValueError("ASC_MLX_REQUEST_DIGEST_OR_SIZE_INVALID")
    raw = json.loads(payload)
    if not isinstance(raw, dict):
        raise ValueError("ASC_MLX_REQUEST_INVALID")
    value = cast(dict[str, Any], raw)
    if (
        value.get("owner") != "advance-screening"
        or value.get("schema_version") != 1
        or value.get("profile") != profile
        or value.get("quality_admitted") is not False
        or not isinstance(value.get("records"), list)
        or not 4 <= len(value["records"]) <= 2000
    ):
        raise ValueError("ASC_MLX_REQUEST_INVALID")
    sites: dict[str, str] = {}
    families: dict[str, str] = {}
    decisions: set[str] = set()
    classes: set[tuple[str, bool]] = set()
    for item in value["records"]:
        if not isinstance(item, dict):
            raise ValueError("ASC_MLX_RECORD_OR_HOLDOUT_INVALID")
        row = cast(dict[str, Any], item)
        if (
            row.get("label_owner") != "advance-screening"
            or row.get("split") not in {"TRAIN", "VALIDATION"}
            or row.get("label") not in {"SUBJECT_MATCH", "SUBJECT_MISMATCH"}
            or not isinstance(row.get("decision_id"), str)
            or not row["decision_id"]
            or row["decision_id"] in decisions
            or not isinstance(row.get("messages"), list)
            or len(row["messages"]) != 2
        ):
            raise ValueError("ASC_MLX_RECORD_OR_HOLDOUT_INVALID")
        decisions.add(row["decision_id"])
        for mapping, name in ((sites, "site_id"), (families, "source_family_id")):
            identity = row.get(name)
            if (
                not isinstance(identity, str)
                or re.fullmatch(r"[0-9a-f]{64}", identity) is None
                or mapping.get(identity, row["split"]) != row["split"]
            ):
                raise ValueError("ASC_MLX_SPLIT_IDENTITY_OR_LEAK_INVALID")
            mapping[identity] = row["split"]
        for item, role in zip(row["messages"], ("system", "user"), strict=True):
            if not isinstance(item, dict):
                raise ValueError("ASC_MLX_MESSAGES_INVALID")
            message = cast(dict[str, Any], item)
            if (
                set(message) != {"role", "content"}
                or message["role"] != role
                or not isinstance(message["content"], str)
                or not message["content"].strip()
            ):
                raise ValueError("ASC_MLX_MESSAGES_INVALID")
        classes.add((row["split"], row["label"] == "SUBJECT_MATCH"))
    if classes != {
        (split, label) for split in ("TRAIN", "VALIDATION") for label in (True, False)
    }:
        raise ValueError("ASC_MLX_NEEDS_INDEPENDENT_CLASSES")
    return value


def tokenize_target(
    tokenizer: Any, row: dict[str, Any], *, profile: TrainingProfile = PROFILE
) -> tuple[list[int], int]:
    """Locate the human boolean; smoothing never creates a score-field label."""
    prompt = tokenizer.apply_chat_template(
        row["messages"],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    prompt += '{"matches_policy":'
    prefix = tokenizer.encode(prompt, add_special_tokens=False)
    literal = "true" if row["label"] == "SUBJECT_MATCH" else "false"
    target = tokenizer.encode(literal, add_special_tokens=False)
    opposite = tokenizer.encode(
        "false" if literal == "true" else "true", add_special_tokens=False
    )
    # Do not silently train a different token boundary from actual generation.
    tokens = tokenizer.encode(prompt + literal, add_special_tokens=False)
    if (
        not prefix
        or len(target) != 1
        or len(opposite) != 1
        or target == opposite
        or tokens != prefix + target
    ):
        raise ValueError("ASC_MLX_BOOLEAN_TOKEN_BOUNDARY_INVALID")
    if len(tokens) > profile["max_sequence_tokens"]:
        raise ValueError("ASC_MLX_TRAINING_CONTEXT_EXCEEDED")
    return tokens, len(prefix)
