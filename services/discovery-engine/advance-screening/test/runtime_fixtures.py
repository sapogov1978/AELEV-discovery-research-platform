"""Synthetic protocol/queue data; never model quality or admission evidence."""

from pathlib import Path
from typing import Any

from advance_screening.events import digest, encode, event, structured
from advance_screening.model_input import model_request


def context(*, body: str = "research " * 30, generation: int = 1) -> dict[str, Any]:
    profile = {
        "subject_area": "research",
        "positive_terms": ["research"],
        "excluded_terms": [],
        "excluded_topics": ["casino"],
    }
    profile["digest"] = digest(encode(profile))
    return {
        "decision_id": "decision",
        "feature_set_id": "capture",
        "material_digest": digest(b"capture"),
        "policy_ref": digest(b"policy"),
        "policy_definition": structured(
            {}, "https://schemas.aelev.dev/crawler-exploration-policy/v1"
        ),
        "original_url": "https://example.gov/",
        "url": "https://example.gov/",
        "depth": 0,
        "features": structured(
            {
                "handoff_request": {
                    "schema_version": "4.0.0",
                    "profile": profile,
                    "document": {
                        "text": body,
                        "languages": ["en"],
                        "literal_signals": [],
                    },
                }
            },
            "https://schemas.aelev.dev/test/features",
        ),
        "observed_at": "2026-10-16T00:00:00Z",
        "delegation_guard": {
            "domain_name": "example.gov",
            "zone_name": "gov",
            "delegation_generation": generation,
            "zone_revision_id": "revision",
        },
    }


def command(job_id: str, material: dict[str, Any], *, action: str = "REQUEST") -> bytes:
    import json

    value = json.loads(
        event(
            "DiscoveryStageCommand",
            {
                "job_id": job_id,
                "frontier_id": job_id + "-frontier",
                "stage": "SCREENING",
                "generation": 1,
                "action": action,
                "context": material,
            },
            identity=job_id + action,
            causation="decision",
        )
    )
    value["source"] = "urn:aelev:base-screening"
    value["data"]["provenance"]["producer_id"] = "base-screening"
    return encode(value)


class SoftwarePredictor:
    """Deterministic queue test double; performs no semantic classification."""

    def __init__(self, path: Path, expected_digest: str) -> None:
        self.bundle_digest = expected_digest
        self.model_ref = "software-workflow-only"
        self.classifier = self
        self.info: dict[str, Any] = {
            "bundle_digest": expected_digest,
            "version": self.model_ref,
            "admission_status": "SOFTWARE_TEST_ONLY",
            "quality_admitted": False,
        }

    def classify(self, context: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "ACCEPT", {
            "model_ref": self.model_ref,
            "bundle_digest": self.bundle_digest,
            "documents": [{"request": model_request(context), "response": None}],
        }
