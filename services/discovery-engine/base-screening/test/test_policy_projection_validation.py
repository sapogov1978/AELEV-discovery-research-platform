from __future__ import annotations

import pytest

from base_screening.policy_projection import (
    apply_localization,
    translation_units,
)


def _source_declaration() -> dict[str, object]:
    return {
        "title": "Public research information",
        "description": "Public information relevant to the declared research scope.",
        "source_language": "en",
        "positive_terms": ["ministry of science", "environmental agency"],
        "negative_terms": ["porn", "pornography"],
    }


def test_localization_preserves_order_and_accepts_equal_translations() -> None:
    source = _source_declaration()
    _, paths, _ = translation_units(source)

    localized = apply_localization(
        source,
        paths,
        [
            "Экономически значимая информация",
            "Публичная информация, влияющая на рынки и экономику.",
            "Министерство науки",
            "Министерство науки",
            "порнография",
            "порнография",
        ],
    )

    assert localized["positive_terms"] == [
        "Министерство науки",
        "Министерство науки",
    ]
    assert localized["negative_terms"] == ["порнография", "порнография"]


def test_localization_still_requires_exact_source_cardinality() -> None:
    source = _source_declaration()
    _, paths, _ = translation_units(source)

    with pytest.raises(ValueError, match="POLICY_LOCALIZATION_CARDINALITY_MISMATCH"):
        apply_localization(source, paths, ["неполный перевод"])


def test_source_declaration_still_requires_unique_terms() -> None:
    source = _source_declaration()
    source["positive_terms"] = ["climate observatory", "climate observatory"]

    with pytest.raises(ValueError, match="POLICY_DECLARATION_TERMS_INVALID"):
        translation_units(source)
