"""Evidence values for literal screening and handoff."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ScreeningEvidence:
    status: str
    profile_ref: str | None
    request_payload: dict[str, object] | None = None
    error_code: str | None = None
