"""Deterministic language-tag normalization for policy localization."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from functools import lru_cache

_LANGUAGE_TAG = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")


@dataclass(frozen=True, slots=True)
class LanguageContext:
    """Canonical language plus optional BCP 47 script and region hints."""

    original_tag: str
    canonical_language: str
    language_name: str
    script: str | None
    region: str | None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def language_context(value: str) -> LanguageContext:
    """Parse a bounded BCP 47-like tag without treating a region as a language."""
    normalized = value.strip().replace("_", "-").lower()
    if not _LANGUAGE_TAG.fullmatch(normalized):
        raise ValueError("language tag is invalid")
    subtags = normalized.split("-")
    canonical = subtags[0]
    script: str | None = None
    region: str | None = None
    for subtag in subtags[1:]:
        if script is None and len(subtag) == 4 and subtag.isalpha():
            script = subtag.title()
        elif region is None and (
            (len(subtag) == 2 and subtag.isalpha())
            or (len(subtag) == 3 and subtag.isdigit())
        ):
            region = subtag.upper()
    return LanguageContext(
        original_tag=normalized,
        canonical_language=canonical,
        language_name=_language_names().get(canonical, canonical),
        script=script,
        region=region,
    )


def canonical_language(value: str) -> str:
    normalized = value.strip().replace("_", "-").lower()
    if not _LANGUAGE_TAG.fullmatch(normalized):
        raise ValueError("language tag is invalid")
    return normalized.split("-", maxsplit=1)[0]


def canonical_languages(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(canonical_language(value) for value in values))


@lru_cache(maxsize=1)
def _language_names() -> dict[str, str]:
    from lingua import Language

    return {
        language.iso_code_639_1.name.lower(): language.name.replace("_", " ").title()
        for language in Language.all()
    }
