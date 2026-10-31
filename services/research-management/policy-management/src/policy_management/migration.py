"""Validated offline import from the former policy owner."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

from policy_management.domain import (
    LegacyPolicyDefinitionV3,
    LegacyPolicyDraftV3,
    LocalizationCommand,
)
from policy_management.repository import Repository


def _digest(value: object) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _legacy_definition(payload: dict[str, Any]) -> LegacyPolicyDefinitionV3:
    raw_content = payload["content"]
    if not isinstance(raw_content, dict):
        raise ValueError("PMS_MIGRATION_CONTENT_INVALID")
    content = cast(dict[str, object], raw_content)
    profile = content.get("subject_profile")
    if not isinstance(profile, dict):
        raise ValueError("PMS_MIGRATION_SUBJECT_DECLARATION_MISSING")
    typed_profile = cast(dict[str, object], profile)
    raw_terms = (
        typed_profile.get("positive_terms"),
        typed_profile.get("excluded_terms"),
        typed_profile.get("excluded_topics"),
    )
    if any(
        not isinstance(value, list)
        or any(not isinstance(item, str) for item in cast(list[object], value))
        for value in raw_terms
    ):
        raise ValueError("PMS_MIGRATION_SUBJECT_DECLARATION_INVALID")
    positive, excluded, excluded_topics = cast(
        tuple[list[str], list[str], list[str]], raw_terms
    )
    return LegacyPolicyDefinitionV3.model_validate(
        {
            "title": payload["title"],
            "description": payload["description"],
            "source_language": payload["source_language"],
            "positive_terms": positive,
            "negative_terms": [*excluded, *excluded_topics],
        }
    )


def _legacy_localization(
    payload: dict[str, Any], definition: LegacyPolicyDefinitionV3, lines: list[str]
) -> list[str]:
    raw_paths = payload["line_paths"]
    path_items = cast(list[object], raw_paths) if isinstance(raw_paths, list) else []
    if (
        not isinstance(raw_paths, list)
        or any(not isinstance(path, str) for path in path_items)
        or len(path_items) != len(lines)
    ):
        raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
    paths = cast(list[str], raw_paths)
    translated = dict(zip(paths, lines, strict=True))
    title = translated.get("/name") or translated.get("/subject_profile/subject_area")
    description = translated.get("/description")
    positive = [
        translated[f"/subject_profile/positive_terms/{index}"]
        for index in range(len(definition.positive_terms))
    ]
    negative_paths = [
        path
        for path in paths
        if (
            path.startswith("/subject_profile/excluded_terms/")
            or path.startswith("/subject_profile/excluded_topics/")
        )
    ]
    if not isinstance(title, str) or not isinstance(description, str):
        raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
    return [
        title,
        description,
        *positive,
        *(translated[path] for path in negative_paths),
    ]


def import_legacy_policy(
    repository: Repository,
    source: Path,
    *,
    actor: str,
    activate: bool,
) -> dict[str, object]:
    payload = cast(dict[str, Any], json.loads(source.read_text(encoding="utf-8")))
    required = {
        "schema_version",
        "title",
        "description",
        "source_language",
        "content_schema",
        "content",
        "content_digest",
        "line_paths",
        "lines",
        "localizations",
        "source_ref",
    }
    if set(payload) != required or payload["schema_version"] != "1.0.0":
        raise ValueError("PMS_MIGRATION_ARTIFACT_INVALID")
    if _digest(payload["content"]) != payload["content_digest"]:
        raise ValueError("PMS_MIGRATION_CONTENT_DIGEST_MISMATCH")
    definition = _legacy_definition(payload)
    record = repository.create_policy(
        LegacyPolicyDraftV3(definition=definition),
        actor=actor,
    )
    policy_ref = str(record["policy_ref"])
    imported = 0
    localizations = payload["localizations"]
    if not isinstance(localizations, list):
        raise ValueError("PMS_MIGRATION_LOCALIZATIONS_INVALID")
    for raw in cast(list[object], localizations):
        if not isinstance(raw, dict):
            raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
        item = cast(dict[str, object], raw)
        if set(item) != {"target_language", "lines"} or not isinstance(
            item["target_language"], str
        ):
            raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
        language = LocalizationCommand(
            target_language=item["target_language"]
        ).target_language
        raw_lines = item["lines"]
        if not isinstance(raw_lines, list):
            raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
        lines = cast(list[object], raw_lines)
        if any(not isinstance(line, str) for line in lines):
            raise ValueError("PMS_MIGRATION_LOCALIZATION_INVALID")
        repository.import_localization(
            policy_ref=policy_ref,
            target_language=language,
            lines=_legacy_localization(payload, definition, cast(list[str], lines)),
        )
        imported += 1
    if activate:
        record = repository.activate(cast(int, record["version"]), actor=actor)
    return {
        "policy_id": record["policy_id"],
        "policy_ref": policy_ref,
        "state": record["state"],
        "source_ref": payload["source_ref"],
        "content_digest": payload["content_digest"],
        "localization_count": imported,
    }
