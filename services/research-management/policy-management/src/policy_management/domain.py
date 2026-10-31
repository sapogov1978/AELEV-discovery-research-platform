"""Policy domain types and canonical content identities."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")


def sha256(value: bytes) -> str:
    """Return the canonical prefixed SHA-256 digest."""
    return "sha256:" + hashlib.sha256(value).hexdigest()


class _PolicyDefinitionBase(BaseModel):
    """Shared behavior of preserved v3 and current v4 declarations."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=4000)
    source_language: str = Field(min_length=2, max_length=35)
    positive_terms: list[str] = Field(min_length=1, max_length=499)
    negative_terms: list[str] = Field(min_length=1, max_length=499)

    @field_validator("source_language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        normalized = value.lower()
        if not LANGUAGE.fullmatch(normalized):
            raise ValueError("invalid language")
        if normalized != "en":
            raise ValueError("policy source language must be English")
        return normalized

    @field_validator("positive_terms", "negative_terms")
    @classmethod
    def validate_terms(cls, value: list[str]) -> list[str]:
        normalized = [term.strip() for term in value]
        if any(not term or len(term) > 12000 for term in normalized):
            raise ValueError("policy terms must contain 1..12000 characters")
        if len(set(normalized)) != len(normalized):
            raise ValueError("policy terms must be unique within each polarity")
        return normalized

    @model_validator(mode="after")
    def validate_symmetry(self) -> Self:
        if len(self.lines) > 1000:
            raise ValueError("policy may contain at most 1000 translated strings")
        overlap = set(self.positive_terms).intersection(self.negative_terms)
        if overlap:
            raise ValueError("positive and negative terms must be disjoint")
        return self

    @property
    def line_paths(self) -> list[str]:
        """Return stable internal translation addresses."""
        return [
            "/title",
            "/description",
            *(f"/positive_terms/{index}" for index in range(len(self.positive_terms))),
            *(f"/negative_terms/{index}" for index in range(len(self.negative_terms))),
        ]

    @property
    def lines(self) -> list[str]:
        """Return the exact strings sent individually to the translator."""
        return [
            self.title,
            self.description,
            *self.positive_terms,
            *self.negative_terms,
        ]

    def localized(self, lines: list[str]) -> dict[str, object]:
        """Build one complete localized declaration from ordered translations."""
        expected = 2 + len(self.positive_terms) + len(self.negative_terms)
        if len(lines) != expected or any(not line for line in lines):
            raise ValueError("localized policy is incomplete")
        positive_end = 2 + len(self.positive_terms)
        return {
            "title": lines[0],
            "description": lines[1],
            "source_language": self.source_language,
            "positive_terms": lines[2:positive_end],
            "negative_terms": lines[positive_end:],
        }

    @property
    def contract_major(self) -> int:
        """Return the Kafka contract major required by this declaration."""
        return 3

    def canonical_bytes(self) -> bytes:
        """Serialize identity-bearing content deterministically."""
        return json.dumps(
            self.model_dump(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()


class LegacyPolicyDefinitionV3(_PolicyDefinitionBase):
    """Preserved v3 declaration created before target actions existed."""


class PolicyDefinition(_PolicyDefinitionBase):
    """Current declaration with independent semantic target actions."""

    target_actions: list[str] = Field(min_length=1, max_length=499)

    @field_validator("target_actions")
    @classmethod
    def validate_target_actions(cls, value: list[str]) -> list[str]:
        normalized = [action.strip() for action in value]
        if any(not action or len(action) > 12000 for action in normalized):
            raise ValueError("target actions must contain 1..12000 characters")
        if len(set(normalized)) != len(normalized):
            raise ValueError("target actions must be unique")
        return normalized

    @property
    def line_paths(self) -> list[str]:
        """Return stable internal translation addresses including actions."""
        return [
            *super().line_paths,
            *(f"/target_actions/{index}" for index in range(len(self.target_actions))),
        ]

    @property
    def lines(self) -> list[str]:
        """Return independently translated policy and action strings."""
        return [*super().lines, *self.target_actions]

    def localized(self, lines: list[str]) -> dict[str, object]:
        """Build one complete v4 localized declaration."""
        if len(lines) != len(self.lines) or any(not line for line in lines):
            raise ValueError("localized policy is incomplete")
        action_start = len(super().lines)
        return {
            **super().localized(lines[:action_start]),
            "target_actions": lines[action_start:],
        }

    @property
    def contract_major(self) -> int:
        """Return the current policy contract major."""
        return 4


type StoredPolicyDefinition = PolicyDefinition | LegacyPolicyDefinitionV3


def parse_stored_definition(value: object) -> StoredPolicyDefinition:
    """Parse an immutable definition without rewriting preserved v3 bytes."""
    if isinstance(value, dict) and "target_actions" in value:
        return PolicyDefinition.model_validate(value)
    return LegacyPolicyDefinitionV3.model_validate(value)


class PolicyDraft(BaseModel):
    """Operator request for a new immutable policy version."""

    model_config = ConfigDict(extra="forbid")
    definition: PolicyDefinition


class LegacyPolicyDraftV3(BaseModel):
    """Internal-only wrapper used to preserve evidenced v3 migrations."""

    model_config = ConfigDict(extra="forbid")
    definition: LegacyPolicyDefinitionV3


class LocalizationCommand(BaseModel):
    """Operator request for the current policy in one language."""

    model_config = ConfigDict(extra="forbid")
    target_language: str = Field(min_length=2, max_length=35)

    @field_validator("target_language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        normalized = value.lower()
        if not LANGUAGE.fullmatch(normalized):
            raise ValueError("invalid language")
        return normalized


class PolicyRecord(BaseModel):
    """Stored policy version returned to operators."""

    model_config = ConfigDict(extra="forbid")
    policy_id: str
    version: int
    state: str
    policy_ref: str
    definition: PolicyDefinition | LegacyPolicyDefinitionV3
    created_by: str
    created_at: datetime
    activated_by: str | None = None
    activated_at: datetime | None = None
    lifecycle_actor: str | None = None
    lifecycle_at: datetime | None = None
    superseded_by: str | None = None

    @classmethod
    def from_mapping(cls, row: object) -> Self:
        return cls.model_validate(row)


def recorded_at() -> str:
    """Return a UTC RFC 3339 timestamp."""
    return datetime.now(UTC).isoformat()
