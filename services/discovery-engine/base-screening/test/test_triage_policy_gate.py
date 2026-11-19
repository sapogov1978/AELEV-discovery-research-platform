# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import cast

from base_screening.policy import ExplorationPolicy
from base_screening.screening_profile import build_screening_profile
from base_screening.triage import DomainTriager, SnapshotFetcher


def test_handoff_uses_the_localized_policy_profile_used_for_screening() -> None:
    source_profile = build_screening_profile(
        "public regulation",
        ("regulated public service",),
        ("gambling",),
        ("casino",),
    )
    localized_profile = {
        "subject_area": "регулирование публичных данных",
        "positive_terms": ["регулируемый публичный сервис"],
        "excluded_topics": ["азартные игры"],
        "excluded_terms": ["казино"],
    }
    policy = ExplorationPolicy(
        "policy",
        1,
        {"name": "policy", "default_action": "RECHECK", "rules": []},
    )
    triager = DomainTriager(
        cast(SnapshotFetcher, object()),
        lambda: policy,
        lambda _frontier, _digest, _at: {},
        localization_provider=lambda _policy, _language: {
            "state": "READY",
            "localization_ref": "sha256:localized",
            "localized_profile": localized_profile,
        },
    )

    document = triager._subject_document(
        policy,
        source_profile,
        url="https://example.test/",
        text="Сайт регулируемого рынка, не казино.",
        languages=("ru",),
        language_confidence_bps=9_900,
    )

    assert document.assessment_profile.subject_area == "регулирование публичных данных"
    assert document.assessment_profile.positive_terms == (
        "регулируемый публичный сервис",
    )
    assert document.assessment_profile.excluded_topics == ("азартные игры",)
    assert document.assessment_profile.excluded_terms == ("казино",)
