"""One-off recovery of the last evidenced legacy policy after its DB was removed."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, cast

from policy_management.domain import LegacyPolicyDraftV3, sha256
from policy_management.repository import Repository

LEGACY_POLICY_ID = "crawler-exploration"


def _objects(value: object) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        item = cast(dict[str, Any], value)
        found.append(item)
        for child in item.values():
            found.extend(_objects(child))
    elif isinstance(value, list):
        for child in cast(list[object], value):
            found.extend(_objects(child))
    return found


def recover_last_evidenced_policy(
    repository: Repository,
    evidence_path: Path,
    *,
    actor: str,
    languages: tuple[str, ...],
) -> dict[str, object]:
    """Recover the highest evidenced legacy version and queue observed languages."""
    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    candidates = [
        item
        for item in _objects(payload)
        if item.get("policy_id") == LEGACY_POLICY_ID
        and isinstance(item.get("policy_version"), int)
        and isinstance(item.get("policy_definition"), dict)
    ]
    if not candidates:
        raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_NOT_FOUND")
    source = max(candidates, key=lambda item: cast(int, item["policy_version"]))
    content = cast(dict[str, object], source["policy_definition"])
    raw_profile = content.get("subject_profile")
    if not isinstance(raw_profile, dict):
        raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_INVALID")
    profile = cast(dict[str, object], raw_profile)
    if profile.get("source_language") != "en":
        raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_INVALID")
    title = content.get("name")
    description = content.get("description")
    if not isinstance(title, str) or not isinstance(description, str):
        raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_INVALID")
    terms: dict[str, list[str]] = {}
    for field in ("positive_terms", "excluded_terms", "excluded_topics"):
        values = profile.get(field)
        if not isinstance(values, list):
            raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_INVALID")
        typed_values = cast(list[object], values)
        if any(not isinstance(item, str) for item in typed_values):
            raise ValueError("PMS_LEGACY_POLICY_EVIDENCE_INVALID")
        terms[field] = cast(list[str], typed_values)
    draft = LegacyPolicyDraftV3.model_validate(
        {
            "definition": {
                "title": title,
                "description": description,
                "source_language": "en",
                "positive_terms": terms["positive_terms"],
                "negative_terms": [
                    *terms["excluded_terms"],
                    *terms["excluded_topics"],
                ],
            },
        }
    )
    record = repository.create_policy(draft, actor=actor)
    record = repository.activate(cast(int, record["version"]), actor=actor)
    queued: list[str] = []
    for language in languages:
        request_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"pms-recovery:{record['policy_ref']}:{language}",
            )
        )
        repository.request_localization(
            request_id=request_id,
            request_digest=sha256(request_id.encode()),
            target_language=language,
            requested_by=actor,
            causation_id=request_id,
        )
        queued.append(language)
    return {
        "policy_ref": record["policy_ref"],
        "state": record["state"],
        "legacy_source_ref": f"{LEGACY_POLICY_ID}:{source['policy_version']}",
        "queued_languages": queued,
    }
