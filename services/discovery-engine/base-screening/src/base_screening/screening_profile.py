"""Versioned policy phrases used by the literal base-screening comparison."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import cast

from base_screening.document_text import normalize_search_text


class ScreeningProfileError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ScreeningProfile:
    subject_area: str
    positive_terms: tuple[str, ...]
    excluded_terms: tuple[str, ...]
    excluded_topics: tuple[str, ...]
    digest: str

    @property
    def reference(self) -> str:
        return self.digest

    def as_dict(self) -> dict[str, object]:
        return {
            "subject_area": self.subject_area,
            "positive_terms": list(self.positive_terms),
            "excluded_terms": list(self.excluded_terms),
            "excluded_topics": list(self.excluded_topics),
            "digest": self.digest,
        }


def build_screening_profile(
    subject_area: str,
    positive_terms: tuple[str, ...],
    excluded_topics: tuple[str, ...],
    excluded_terms: tuple[str, ...] = (),
) -> ScreeningProfile:
    document = {
        "subject_area": _required_text(subject_area, "subject_area", 500),
        "positive_terms": list(_bounded_unique_terms(positive_terms, "positive_terms")),
        "excluded_terms": list(_bounded_unique_terms(excluded_terms, "excluded_terms")),
        "excluded_topics": list(
            _bounded_unique_terms(excluded_topics, "excluded_topics")
        ),
    }
    payload = json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return ScreeningProfile(
        subject_area=str(document["subject_area"]),
        positive_terms=tuple(cast(list[str], document["positive_terms"])),
        excluded_terms=tuple(cast(list[str], document["excluded_terms"])),
        excluded_topics=tuple(cast(list[str], document["excluded_topics"])),
        digest="sha256:" + hashlib.sha256(payload).hexdigest(),
    )


def parse_screening_profile(value: object) -> ScreeningProfile:
    if not isinstance(value, dict):
        raise ScreeningProfileError("profile must be an object")
    profile = cast(dict[str, object], value)
    if set(profile) != {
        "subject_area",
        "positive_terms",
        "excluded_terms",
        "excluded_topics",
        "digest",
    }:
        raise ScreeningProfileError("profile fields are invalid")
    parsed = build_screening_profile(
        _required_text(profile["subject_area"], "subject_area", 500),
        _string_array(profile["positive_terms"], "positive_terms"),
        _string_array(profile["excluded_topics"], "excluded_topics"),
        _string_array(profile["excluded_terms"], "excluded_terms"),
    )
    if profile["digest"] != parsed.digest:
        raise ScreeningProfileError("profile digest does not match")
    return parsed


def matched_literal_terms(text: str, terms: tuple[str, ...]) -> tuple[str, ...]:
    """Return exact normalized word or phrase signals without substring matches."""
    normalized_text = normalize_search_text(text)
    return tuple(
        term
        for term in terms
        if re.search(
            rf"(?<!\w){re.escape(normalize_search_text(term))}(?!\w)",
            normalized_text,
        )
        is not None
    )


def _string_array(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ScreeningProfileError(f"{field} must be an array")
    return tuple(_required_text(item, field, 500) for item in cast(list[object], value))


def _bounded_unique_terms(values: tuple[str, ...], field: str) -> tuple[str, ...]:
    if len(values) > 100:
        raise ScreeningProfileError(f"{field} must contain at most 100 items")
    normalized = tuple(_required_text(item, field, 500) for item in values)
    if len(set(normalized)) != len(normalized):
        raise ScreeningProfileError(f"{field} contains duplicates")
    return normalized


def _required_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ScreeningProfileError(f"{field} is invalid")
    return value.strip()
