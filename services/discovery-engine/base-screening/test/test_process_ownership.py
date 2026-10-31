from __future__ import annotations

from base_screening.processes import ROLES


def test_base_screening_owns_only_current_runtime_roles() -> None:
    assert ROLES == (
        "durable-delivery",
        "snapshot-recovery",
        "triage",
        "outbox",
        "delta-consumer",
    )
    assert not set(ROLES).intersection(
        {
            "cascade",
            "content-check",
            "exploration",
            "fast-inference",
            "inference",
            "learning",
            "localization",
            "policy-application",
            "release",
            "review-translation",
            "selection",
            "trainer",
            "translation",
        }
    )
