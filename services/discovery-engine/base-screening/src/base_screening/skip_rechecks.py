"""Durable staged rechecks for pages that remain in the SKIP route."""

from __future__ import annotations

SKIP_RECHECK_DAYS: tuple[tuple[str, int], ...] = (
    ("RECHECK10", 10),
    ("RECHECK30", 30),
    ("RECHECK100", 100),
    ("RECHECK300", 300),
    ("RECHECK1000", 1000),
)

SKIP_RECHECK_STAGES = frozenset(stage for stage, _days in SKIP_RECHECK_DAYS)
_DAYS_BY_STAGE: dict[str, int] = dict(SKIP_RECHECK_DAYS)


def next_skip_recheck_stage(current: str | None) -> str:
    """Return the next stage, retaining the final stage indefinitely."""
    if current is None:
        return SKIP_RECHECK_DAYS[0][0]
    for index, (stage, _days) in enumerate(SKIP_RECHECK_DAYS):
        if stage != current:
            continue
        if index + 1 == len(SKIP_RECHECK_DAYS):
            return stage
        return SKIP_RECHECK_DAYS[index + 1][0]
    raise ValueError("skip recheck stage is invalid")


def skip_recheck_seconds(stage: str) -> int:
    """Return the exact wait for one persisted stage."""
    try:
        return _DAYS_BY_STAGE[stage] * 24 * 60 * 60
    except KeyError as error:
        raise ValueError("skip recheck stage is invalid") from error


def skip_recheck_days(stage: str) -> int:
    """Return the operator-facing number of days for one stage."""
    try:
        return _DAYS_BY_STAGE[stage]
    except KeyError as error:
        raise ValueError("skip recheck stage is invalid") from error
