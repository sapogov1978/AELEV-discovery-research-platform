"""Synthetic v2 owner contracts; never model-quality or runtime evidence."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from test_pipeline_contracts import accepted_event as legacy_accepted_event

from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import POLICY_SOURCE


def publication(major: int = 4) -> dict[str, Any]:
    definition: dict[str, Any] = {
        "title": "Public observations",
        "description": "Research independently evidenced public changes.",
        "source_language": "en",
        "positive_terms": ["observations"],
        "negative_terms": ["advertising"],
    }
    if major == 4:
        definition["target_actions"] = ["Use a verified downstream capability"]
    policy_ref = digest(encode(definition))
    return {
        "specversion": "1.0",
        "id": "publication-event",
        "source": POLICY_SOURCE,
        "type": f"com.aelev.policy-published.v{major}",
        "subject": "policy/" + policy_ref,
        "data": {
            **definition,
            "policy_ref": policy_ref,
            "publication_id": "published-1",
        },
    }


def accepted_event(policy_ref: str) -> bytes:
    event = json.loads(legacy_accepted_event())
    event["data"]["policy_ref"] = policy_ref
    return encode(event)


def model_output(
    document: Mapping[str, object], role: str = "SENSOR"
) -> dict[str, Any]:
    kinds = {
        "SENSOR": ("UPDATE_CONTINUITY",),
        "ACTOR": ("AVAILABLE_INTERACTION",),
        "BOTH": ("UPDATE_CONTINUITY", "AVAILABLE_INTERACTION"),
    }[role]
    evidence = {
        "evidence_url": document["url"],
        "evidence_digest": document["content_digest"],
    }
    return {
        "decision": "SUITABLE",
        "candidates": [
            {
                "seed_url": document["url"],
                "description": "Synthetic bounded-contract candidate",
                "access_points": [
                    {
                        "url": document["url"],
                        "description": "Synthetic observation surface",
                        **evidence,
                        "role": role,
                        "proofs": [
                            {
                                "kind": kind,
                                **evidence,
                                "explanation": (
                                    "Synthetic transport proof, not a quality finding."
                                ),
                            }
                            for kind in kinds
                        ],
                    }
                ],
            }
        ],
        "unknown_scope": "Only synthetic source material was read.",
    }
