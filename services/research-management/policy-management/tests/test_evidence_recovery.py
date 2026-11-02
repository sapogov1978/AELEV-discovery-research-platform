from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from policy_management.domain import LegacyPolicyDraftV3
from policy_management.evidence_recovery import recover_last_evidenced_policy
from policy_management.repository import Repository


class EvidenceRepository:
    def __init__(self) -> None:
        self.draft: LegacyPolicyDraftV3 | None = None
        self.languages: list[str] = []

    def create_policy(
        self, draft: LegacyPolicyDraftV3, *, actor: str
    ) -> dict[str, object]:
        assert actor == "migration:test"
        self.draft = draft
        return {
            "policy_id": "policy-id",
            "version": 1,
            "policy_ref": "sha256:policy",
            "state": "DRAFT",
        }

    def activate(self, version: int, *, actor: str) -> dict[str, object]:
        assert version == 1
        assert actor == "migration:test"
        return {
            "policy_id": "policy-id",
            "version": version,
            "policy_ref": "sha256:policy",
            "state": "ACTIVE",
        }

    def request_localization(self, **values: object) -> dict[str, object]:
        self.languages.append(str(values["target_language"]))
        return {"state": "PENDING"}


def legacy(version: int, subject: str) -> dict[str, object]:
    return {
        "policy_id": "crawler-exploration",
        "policy_version": version,
        "policy_definition": {
            "name": "Старое название",
            "description": "Старое описание",
            "subject_profile": {
                "source_language": "en",
                "subject_area": subject,
                "positive_terms": ["climate observatory"],
                "excluded_terms": ["casino"],
                "excluded_topics": ["gambling"],
            },
        },
    }


def test_recovers_highest_evidenced_version_in_english(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.json"
    evidence.write_text(
        json.dumps({"older": legacy(6, "old"), "last": legacy(7, "public research")}),
        encoding="utf-8",
    )
    fake = EvidenceRepository()

    result = recover_last_evidenced_policy(
        cast(Repository, fake),
        evidence,
        actor="migration:test",
        languages=("ru", "zh", "it"),
    )

    assert result["legacy_source_ref"] == "crawler-exploration:7"
    assert result["state"] == "ACTIVE"
    assert fake.languages == ["ru", "zh", "it"]
    assert fake.draft is not None
    assert fake.draft.definition.source_language == "en"
    assert fake.draft.definition.title == "Старое название"
    assert fake.draft.definition.description == "Старое описание"
    assert fake.draft.definition.positive_terms == ["climate observatory"]
    assert fake.draft.definition.negative_terms == ["casino", "gambling"]
