"""Validate immutable handoff material, without upstream model dependencies."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .events import digest, encode, object_value, unwrap


def normalize_search_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def canonical_language(value: str) -> str:
    if re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*", value) is None:
        raise ValueError("ASC_LANGUAGE_INVALID")
    return value.split("-", 1)[0].lower()


def parse_profile(value: object) -> dict[str, Any]:
    profile = object_value(value)
    material = {key: item for key, item in profile.items() if key != "digest"}
    if digest(encode(material)) != profile.get("digest"):
        raise ValueError("ASC_PROFILE_DIGEST_MISMATCH")
    return profile


def model_request(context: dict[str, Any]) -> dict[str, Any]:
    features = unwrap(context["features"])
    request = object_value(
        features.get("handoff_request", features.get("semantic_request"))
    )
    profile = parse_profile(request.get("profile"))
    if (
        features.get(
            "profile_ref", features.get("semantic_profile_ref", profile["digest"])
        )
        != profile["digest"]
    ):
        raise ValueError("ASC_PROFILE_REFERENCE_MISMATCH")
    document = object_value(request.get("document"))
    body = document.get("text")
    if not isinstance(body, str) or not body.strip() or len(body) > 12_000:
        raise ValueError("ASC_DOCUMENT_TEXT_UNAVAILABLE")
    return request
