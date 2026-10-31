"""Read existing owned projections once; scrapes only render a bounded snapshot."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from .repository import Repository
from .training import TrainingService


def observe(repository: Repository) -> dict[str, Any]:
    """Reuse the operator's exact counting and human-label eligibility rules."""
    return {
        "jobs": repository.jobs(limit=0),
        "processing": repository.processing(),
        "model": TrainingService(repository.engine).status(),
    }


def render(value: dict[str, Any], *, now: datetime | None = None) -> str:
    """Render no URLs, job IDs, operator data or unbounded label cardinality."""
    current = now or datetime.now(UTC)
    observed = datetime.fromisoformat(value["measured_at"])
    age = (current - observed).total_seconds()
    fresh = value.get("refresh_error") is None and 0 <= age <= 60
    jobs = value["jobs"]
    activity = jobs["activity"]
    model = value["model"]
    lines: list[str] = []

    def gauge(
        name: str, number: int | float, labels: dict[str, str] | None = None
    ) -> None:
        full_name = "aelev_asc_" + name
        suffix = ""
        if labels:
            suffix = (
                "{"
                + ",".join(
                    key + "=" + json.dumps(text, ensure_ascii=False)
                    for key, text in labels.items()
                )
                + "}"
            )
        lines.extend((f"# TYPE {full_name} gauge", f"{full_name}{suffix} {number}"))

    gauge("observation_timestamp_seconds", observed.timestamp())
    gauge("observation_refresh_ok", int(fresh))
    gauge("processing_enabled", int(value["processing"]["processing_enabled"]))
    gauge("processing_requested", int(value["processing"]["processing_requested"]))
    gauge("queue_depth", jobs["queue"]["depth"])
    gauge("operator_required", jobs["queue"]["operator_required"])
    gauge(
        "received_jobs",
        jobs.get("intake", {}).get(
            "received_jobs", sum(row["count"] for row in jobs["counts"])
        ),
    )
    if "intake" in jobs:
        gauge("withdrawn_unfinished_jobs", jobs["intake"]["withdrawn_unfinished_jobs"])
    gauge("published_jobs", jobs["handoffs"]["published_jobs"])
    gauge("rejected_jobs", jobs["outcomes"]["rejected"])
    gauge("processed_jobs", activity["processed_jobs"])
    gauge("processed_last_hour", activity["completed_last_hour"])
    gauge("processed_per_hour_24h", activity["completed_last_24_hours"] / 24)
    gauge("training_active", int(model["training"]["active"]))
    gauge("trainer_available", int(model["training"]["trainer_available"]))
    # Missing/limited eligibility must not become a fabricated zero.
    for key in ("eligible_count", "positive_count", "negative_count"):
        if model["labels"][key] is not None:
            gauge("training_" + key, model["labels"][key])
    gauge("model_state", 1, {"state": model["model"]["status"]})
    info = model["model"].get("info")
    if info:
        gauge(
            "model_info",
            1,
            {
                "name": str(info.get("name") or "unknown")[:120],
                "quantization": str(info.get("quantization") or "unknown")[:32],
                "version": str(info.get("version") or "unknown")[:160],
                "admission": str(info.get("admission_status") or "UNKNOWN")[:40],
            },
        )
        gauge("model_quality_admitted", int(bool(info.get("quality_admitted"))))
    return "\n".join(lines) + "\n"
