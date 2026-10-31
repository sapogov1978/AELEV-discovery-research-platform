from __future__ import annotations

import pytest

from base_screening.languages import (
    canonical_language,
    canonical_languages,
    language_context,
)


def test_regional_language_tag_keeps_evidence_but_reuses_base_language() -> None:
    context = language_context("ES_es")

    assert context.original_tag == "es-es"
    assert context.canonical_language == "es"
    assert context.language_name == "Spanish"
    assert context.region == "ES"


def test_script_and_region_are_diagnostics_not_localization_identity() -> None:
    context = language_context("zh-Hant-CN")

    assert context.canonical_language == "zh"
    assert context.language_name == "Chinese"
    assert context.script == "Hant"
    assert context.region == "CN"
    assert canonical_languages(("zh-Hant-CN", "zh-CN", "en-US")) == (
        "zh",
        "en",
    )


def test_invalid_language_tag_is_rejected() -> None:
    with pytest.raises(ValueError, match="language tag is invalid"):
        canonical_language("Spain")
