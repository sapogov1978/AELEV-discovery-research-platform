"""Build the model-independent handoff to the next screening stage."""

from __future__ import annotations

from base_screening.screening_evidence import ScreeningEvidence
from base_screening.screening_profile import ScreeningProfile, matched_literal_terms


class ScreeningHandoffBuilder:
    def prepare(
        self,
        text: str,
        *,
        languages: tuple[str, ...],
        profile: ScreeningProfile | None,
    ) -> ScreeningEvidence:
        request: dict[str, object] | None = None
        if profile is not None:
            request = {
                "schema_version": "4.0.0",
                "profile": profile.as_dict(),
                "document": {
                    "text": text.strip()[:12_000],
                    "languages": list(languages),
                    "literal_signals": list(
                        matched_literal_terms(text, profile.excluded_terms)
                    ),
                },
            }
        return ScreeningEvidence(
            status="DEFERRED" if profile else "NOT_REQUESTED",
            profile_ref=profile.reference if profile else None,
            request_payload=request,
        )
