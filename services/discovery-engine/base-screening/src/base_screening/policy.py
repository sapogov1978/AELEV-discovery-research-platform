from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import cast

from base_screening.document_text import normalize_search_text
from base_screening.languages import canonical_language
from base_screening.screening_evidence import ScreeningEvidence
from base_screening.screening_profile import (
    ScreeningProfile,
    ScreeningProfileError,
    build_screening_profile,
)

_FEATURES = {
    "character_encoding",
    "content_age_years",
    "content_type",
    "declared_languages",
    "detected_languages",
    "encoding_source",
    "hostname_labels",
    "last_change_interval_hours",
    "language_confidence_bps",
    "machine_readable",
    "text",
    "truncated",
    "unchanged_for_days",
}
_OPERATORS = {
    "contains_all",
    "contains_any",
    "equals_any",
    "gte",
    "is",
    "lte",
}
_REASON = re.compile(r"^[A-Z][A-Z0-9_]{2,127}$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")

INITIAL_POLICY_DEFINITION: dict[str, object] = {
    "name": "Initial generic exploration policy",
    "description": (
        "Нейтральная начальная политика: машиночитаемые источники исследуются "
        "глубже, остальные цели ожидают повторной проверки или новой политики."
    ),
    "default_action": "RECHECK",
    "rules": [],
}


class PolicyValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ExtractedFeatures:
    extractor_version: str
    hostname_labels: tuple[str, ...]
    content_type: str
    character_encoding: str
    encoding_source: str
    declared_languages: tuple[str, ...]
    detected_languages: tuple[str, ...]
    language_confidence_bps: int | None
    language_detector_version: str
    text_normalizer_version: str
    semantic_status: str
    semantic_profile_ref: str | None
    semantic_error_code: str | None
    machine_readable: bool
    truncated: bool
    title: str
    metadata: tuple[str, ...]
    headings: tuple[str, ...]
    text_excerpt: str
    latest_content_date: str | None
    content_age_years: int | None
    last_change_interval_hours: int | None
    unchanged_for_days: int | None
    semantic_request: dict[str, object] | None = None
    localization_status: str = "NOT_REQUIRED"
    localization_ref: str | None = None
    literal_subject_matches: tuple[str, ...] = ()
    literal_excluded_matches: tuple[str, ...] = ()
    subject_cascade_status: str = "NOT_APPLICABLE"
    filter_stage: str = "NOT_APPLICABLE"
    representative_sample_complete: bool | None = None
    representative_documents: tuple[dict[str, object], ...] = ()
    page_disposition: str = "NOT_PARKED"
    page_disposition_detector_version: str = "unknown"
    page_disposition_evidence: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "extractor_version": self.extractor_version,
            "hostname_labels": list(self.hostname_labels),
            "content_type": self.content_type,
            "character_encoding": self.character_encoding,
            "encoding_source": self.encoding_source,
            "declared_languages": list(self.declared_languages),
            "detected_languages": list(self.detected_languages),
            "language_confidence_bps": self.language_confidence_bps,
            "language_detector_version": self.language_detector_version,
            "text_normalizer_version": self.text_normalizer_version,
            "handoff_status": self.semantic_status,
            "profile_ref": self.semantic_profile_ref,
            "handoff_error_code": self.semantic_error_code,
            "handoff_request": self.semantic_request,
            "localization_status": self.localization_status,
            "localization_ref": self.localization_ref,
            "literal_subject_matches": list(self.literal_subject_matches),
            "literal_excluded_matches": list(self.literal_excluded_matches),
            "subject_cascade_status": self.subject_cascade_status,
            "filter_stage": self.filter_stage,
            "representative_sample_complete": self.representative_sample_complete,
            "representative_documents": list(self.representative_documents),
            "page_disposition": self.page_disposition,
            "page_disposition_detector_version": (
                self.page_disposition_detector_version
            ),
            "page_disposition_evidence": list(self.page_disposition_evidence),
            "machine_readable": self.machine_readable,
            "truncated": self.truncated,
            "title": self.title,
            "metadata": list(self.metadata),
            "headings": list(self.headings),
            "text_excerpt": self.text_excerpt,
            "latest_content_date": self.latest_content_date,
            "content_age_years": self.content_age_years,
            "last_change_interval_hours": self.last_change_interval_hours,
            "unchanged_for_days": self.unchanged_for_days,
        }

    def with_semantic_assessment(
        self, assessment: ScreeningEvidence
    ) -> ExtractedFeatures:
        return replace(
            self,
            semantic_status=assessment.status,
            semantic_profile_ref=assessment.profile_ref,
            semantic_error_code=assessment.error_code,
            semantic_request=assessment.request_payload,
        )

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> ExtractedFeatures:
        return cls(
            extractor_version=str(value["extractor_version"]),
            hostname_labels=tuple(
                str(item) for item in cast(Sequence[object], value["hostname_labels"])
            ),
            content_type=str(value["content_type"]),
            character_encoding=str(value.get("character_encoding", "unknown")),
            encoding_source=str(value.get("encoding_source", "unknown")),
            declared_languages=tuple(
                str(item)
                for item in cast(Sequence[object], value.get("declared_languages", ()))
            ),
            detected_languages=tuple(
                str(item)
                for item in cast(Sequence[object], value.get("detected_languages", ()))
            ),
            language_confidence_bps=(
                int(cast(int, value["language_confidence_bps"]))
                if value.get("language_confidence_bps") is not None
                else None
            ),
            language_detector_version=str(
                value.get("language_detector_version", "unknown")
            ),
            text_normalizer_version=str(
                value.get("text_normalizer_version", "unknown")
            ),
            semantic_status=str(
                value.get(
                    "handoff_status", value.get("semantic_status", "NOT_REQUESTED")
                )
            ),
            semantic_profile_ref=(
                str(value.get("profile_ref", value.get("semantic_profile_ref")))
                if value.get("profile_ref", value.get("semantic_profile_ref"))
                is not None
                else None
            ),
            semantic_error_code=(
                str(value.get("handoff_error_code", value.get("semantic_error_code")))
                if value.get("handoff_error_code", value.get("semantic_error_code"))
                is not None
                else None
            ),
            semantic_request=_optional_json_object(
                value.get("handoff_request", value.get("semantic_request"))
            ),
            localization_status=str(value.get("localization_status", "NOT_REQUIRED")),
            localization_ref=(
                str(value["localization_ref"])
                if value.get("localization_ref") is not None
                else None
            ),
            literal_subject_matches=tuple(
                str(item)
                for item in cast(
                    Sequence[object], value.get("literal_subject_matches", ())
                )
            ),
            literal_excluded_matches=tuple(
                str(item)
                for item in cast(
                    Sequence[object], value.get("literal_excluded_matches", ())
                )
            ),
            subject_cascade_status=str(
                value.get("subject_cascade_status", "NOT_APPLICABLE")
            ),
            filter_stage=str(value.get("filter_stage", "NOT_APPLICABLE")),
            representative_sample_complete=(
                bool(value["representative_sample_complete"])
                if value.get("representative_sample_complete") is not None
                else None
            ),
            representative_documents=tuple(
                cast(dict[str, object], item)
                for item in cast(
                    Sequence[object], value.get("representative_documents", ())
                )
                if isinstance(item, dict)
            ),
            page_disposition=str(value.get("page_disposition", "NOT_PARKED")),
            page_disposition_detector_version=str(
                value.get("page_disposition_detector_version", "unknown")
            ),
            page_disposition_evidence=tuple(
                str(item)
                for item in cast(
                    Sequence[object], value.get("page_disposition_evidence", ())
                )
            ),
            machine_readable=bool(value["machine_readable"]),
            truncated=bool(value["truncated"]),
            title=str(value.get("title", "")),
            metadata=tuple(
                str(item) for item in cast(Sequence[object], value.get("metadata", ()))
            ),
            headings=tuple(
                str(item) for item in cast(Sequence[object], value.get("headings", ()))
            ),
            text_excerpt=str(value.get("text_excerpt", "")),
            latest_content_date=(
                str(value["latest_content_date"])
                if value.get("latest_content_date")
                else None
            ),
            content_age_years=(
                int(cast(int, value["content_age_years"]))
                if value.get("content_age_years") is not None
                else None
            ),
            last_change_interval_hours=(
                int(cast(int, value["last_change_interval_hours"]))
                if value.get("last_change_interval_hours") is not None
                else None
            ),
            unchanged_for_days=(
                int(cast(int, value["unchanged_for_days"]))
                if value.get("unchanged_for_days") is not None
                else None
            ),
        )

    @property
    def searchable_text(self) -> str:
        return normalize_search_text(
            " ".join((self.title, *self.metadata, *self.headings, self.text_excerpt))
        )


def _optional_json_object(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("handoff payload is invalid")
    item = cast(dict[object, object], value)
    if not all(isinstance(key, str) for key in item):
        raise ValueError("handoff payload is invalid")
    return dict(cast(dict[str, object], value))


@dataclass(frozen=True, slots=True)
class ExplorationPolicy:
    policy_id: str
    version: int
    definition: Mapping[str, object]
    pms_policy_ref: str | None = None

    @property
    def reference(self) -> str:
        return self.pms_policy_ref or f"{self.policy_id}:{self.version}"


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    state: str
    reason_codes: tuple[str, ...]


def validate_policy_definition(definition: Mapping[str, object]) -> dict[str, object]:
    allowed = {
        "name",
        "description",
        "default_action",
        "subject_profile",
        "handoff_mode",
        "source_freshness",
        "rules",
    }
    unknown = set(definition) - allowed
    if unknown:
        raise PolicyValidationError(
            f"unknown policy fields: {', '.join(sorted(unknown))}"
        )
    if "source_freshness" in definition:
        freshness = definition["source_freshness"]
        if not isinstance(freshness, dict) or set(
            cast(dict[str, object], freshness)
        ) != {"max_material_age_days"}:
            raise PolicyValidationError("source_freshness fields are invalid")
        age = cast(dict[str, object], freshness)["max_material_age_days"]
        if not isinstance(age, int) or isinstance(age, bool) or not 1 <= age <= 36500:
            raise PolicyValidationError(
                "max_material_age_days must be between 1 and 36500"
            )
    name = _bounded_text(definition.get("name"), "name", 200)
    description = _bounded_text(
        definition.get("description", ""), "description", 2000, allow_empty=True
    )
    default_action = _action(definition.get("default_action"), "default_action")
    raw_rules = definition.get("rules")
    if not isinstance(raw_rules, list):
        raise PolicyValidationError("rules must contain between 0 and 500 entries")
    typed_rules = cast(list[object], raw_rules)
    if len(typed_rules) > 500:
        raise PolicyValidationError("rules must contain between 0 and 500 entries")
    rules: list[dict[str, object]] = []
    seen: set[str] = set()
    for index, item in enumerate(typed_rules):
        if not isinstance(item, dict):
            raise PolicyValidationError(f"rule {index} must be an object")
        rule = _validate_rule(cast(dict[str, object], item), index)
        rule_id = str(rule["rule_id"])
        if rule_id in seen:
            raise PolicyValidationError(f"duplicate rule_id: {rule_id}")
        seen.add(rule_id)
        rules.append(rule)
    subject_profile = _subject_profile_definition(definition.get("subject_profile"))
    result: dict[str, object] = {
        "name": name,
        "description": description,
        "default_action": default_action,
        "rules": rules,
    }
    if "source_freshness" in definition:
        result["source_freshness"] = dict(
            cast(dict[str, object], definition["source_freshness"])
        )
    if "handoff_mode" in definition:
        mode = definition["handoff_mode"]
        if not isinstance(mode, str) or mode not in {
            "OPERATOR_ACCEPT",
            "AUTOMATIC_REVIEWABLE",
        }:
            raise PolicyValidationError("handoff_mode is invalid")
        result["handoff_mode"] = mode
    if subject_profile is not None:
        result["subject_profile"] = subject_profile
    return result


def policy_digest(definition: Mapping[str, object]) -> str:
    normalized = validate_policy_definition(definition)
    payload = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def evaluate_policy(
    policy: ExplorationPolicy,
    features: ExtractedFeatures,
    *,
    now: datetime | None = None,
) -> PolicyDecision:
    """Apply only deterministic policy and literal screening rules."""
    del now
    definition = validate_policy_definition(policy.definition)
    if semantic_profile_from_definition(definition) is not None:
        if features.localization_status != "READY":
            return PolicyDecision("RECHECK", ("POLICY_LOCALIZATION_PENDING",))
        if features.subject_cascade_status == "LITERAL_EXCLUSION":
            return PolicyDecision("SKIP", ("POLICY_LITERAL_EXCLUSION",))
        return PolicyDecision("RECHECK", ("POLICY_NEXT_STAGE_PENDING",))

    for item in cast(list[dict[str, object]], definition["rules"]):
        if _matches(item, features):
            return PolicyDecision(str(item["action"]), (str(item["reason_code"]),))
    return PolicyDecision(
        str(definition["default_action"]),
        ("POLICY_DEFAULT_ACTION",),
    )


def _validate_rule(item: dict[str, object], index: int) -> dict[str, object]:
    allowed = {
        "rule_id",
        "feature",
        "operator",
        "values",
        "action",
        "reason_code",
    }
    unknown = set(item) - allowed
    if unknown:
        raise PolicyValidationError(
            f"rule {index} has unknown fields: {', '.join(sorted(unknown))}"
        )
    rule_id = _bounded_text(item.get("rule_id"), f"rule {index} rule_id", 128)
    feature = _bounded_text(item.get("feature"), f"rule {index} feature", 64)
    operator = _bounded_text(item.get("operator"), f"rule {index} operator", 32)
    if feature not in _FEATURES:
        raise PolicyValidationError(f"rule {index} feature is not supported")
    if operator not in _OPERATORS:
        raise PolicyValidationError(f"rule {index} operator is not supported")
    raw_values = item.get("values")
    if not isinstance(raw_values, list):
        raise PolicyValidationError(f"rule {index} values must contain 1..100 entries")
    typed_values = cast(list[object], raw_values)
    if not typed_values or len(typed_values) > 100:
        raise PolicyValidationError(f"rule {index} values must contain 1..100 entries")
    values: list[str | int | bool] = []
    for value in typed_values:
        if (
            isinstance(value, bool)
            or isinstance(value, int)
            and not isinstance(value, bool)
        ):
            values.append(value)
        elif isinstance(value, str) and 0 < len(value) <= 200:
            values.append(normalize_search_text(value))
        else:
            raise PolicyValidationError(f"rule {index} contains an invalid value")
    _validate_operator(feature, operator, values, index)
    action = _action(item.get("action"), f"rule {index} action")
    reason_code = _bounded_text(
        item.get("reason_code"), f"rule {index} reason_code", 128
    )
    if not _REASON.fullmatch(reason_code):
        raise PolicyValidationError(f"rule {index} reason_code is invalid")
    result: dict[str, object] = {
        "rule_id": rule_id,
        "feature": feature,
        "operator": operator,
        "values": values,
        "action": action,
        "reason_code": reason_code,
    }
    return result


def _validate_operator(
    feature: str, operator: str, values: list[str | int | bool], index: int
) -> None:
    boolean = feature in {"machine_readable", "truncated"}
    numeric = feature in {
        "content_age_years",
        "last_change_interval_hours",
        "language_confidence_bps",
        "unchanged_for_days",
    }
    textual = feature in {
        "content_type",
        "character_encoding",
        "declared_languages",
        "detected_languages",
        "encoding_source",
        "hostname_labels",
        "text",
    }
    valid = (
        boolean
        and operator == "is"
        and len(values) == 1
        and isinstance(values[0], bool)
        or numeric
        and operator in {"gte", "lte"}
        and len(values) == 1
        and isinstance(values[0], int)
        or textual
        and operator in {"contains_all", "contains_any", "equals_any"}
        and all(isinstance(value, str) for value in values)
    )
    if not valid:
        raise PolicyValidationError(f"rule {index} operator does not match its feature")


def _matches(rule: Mapping[str, object], features: ExtractedFeatures) -> bool:
    feature = str(rule["feature"])
    operator = str(rule["operator"])
    values = cast(list[str | int | bool], rule["values"])
    actual: object
    if feature == "text":
        actual = features.searchable_text
    else:
        actual = getattr(features, feature)
    if operator == "is":
        return actual is values[0]
    if operator in {"gte", "lte"}:
        if actual is None:
            return False
        return (
            int(cast(int, actual)) >= int(cast(int, values[0]))
            if operator == "gte"
            else int(cast(int, actual)) <= int(cast(int, values[0]))
        )
    needles = tuple(str(value) for value in values)
    if isinstance(actual, tuple):
        haystacks = tuple(
            str(value).lower() for value in cast(tuple[object, ...], actual)
        )
        hits = tuple(
            any(
                needle == value if operator == "equals_any" else needle in value
                for value in haystacks
            )
            for needle in needles
        )
    else:
        haystack = str(actual).lower()
        hits = tuple(
            needle == haystack if operator == "equals_any" else needle in haystack
            for needle in needles
        )
    if operator == "contains_all":
        return all(hits)
    return any(hits)


def _subject_profile_definition(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PolicyValidationError("subject_profile must be an object")
    item = cast(dict[str, object], value)
    required = {
        "source_language",
        "subject_area",
        "positive_terms",
        "excluded_terms",
        "excluded_topics",
        "minimum_subject_similarity_bps",
        "excluded_topic_similarity_bps",
    }
    allowed = required
    if not (set(item).issubset(allowed) and required.issubset(item)):
        raise PolicyValidationError("subject_profile fields are invalid")
    source_language_value = item["source_language"]
    if not isinstance(source_language_value, str) or not _LANGUAGE.fullmatch(
        source_language_value.lower()
    ):
        raise PolicyValidationError("source_language is invalid")
    try:
        source_language = canonical_language(source_language_value)
    except ValueError as error:
        raise PolicyValidationError("source_language is invalid") from error
    subject_area = _bounded_text(item["subject_area"], "subject_area", 500)
    positive_terms = _text_values(item["positive_terms"], "positive_terms")
    excluded_terms = _text_values(item["excluded_terms"], "excluded_terms")
    excluded_topics = _text_values(item["excluded_topics"], "excluded_topics")
    minimum_subject = _basis_points(
        item["minimum_subject_similarity_bps"],
        "minimum_subject_similarity_bps",
    )
    excluded_topic = _basis_points(
        item["excluded_topic_similarity_bps"],
        "excluded_topic_similarity_bps",
    )
    try:
        build_screening_profile(
            subject_area,
            tuple(positive_terms),
            tuple(excluded_topics),
            tuple(excluded_terms),
        )
    except ScreeningProfileError as error:
        raise PolicyValidationError(str(error)) from error
    result: dict[str, object] = {
        "source_language": source_language,
        "subject_area": subject_area,
        "positive_terms": positive_terms,
        "excluded_terms": excluded_terms,
        "excluded_topics": excluded_topics,
        "minimum_subject_similarity_bps": minimum_subject,
        "excluded_topic_similarity_bps": excluded_topic,
    }
    return result


def semantic_profile_from_definition(
    definition: Mapping[str, object],
) -> ScreeningProfile | None:
    normalized = _subject_profile_definition(definition.get("subject_profile"))
    if normalized is None:
        return None
    try:
        return build_screening_profile(
            str(normalized["subject_area"]),
            tuple(cast(list[str], normalized["positive_terms"])),
            tuple(cast(list[str], normalized["excluded_topics"])),
            tuple(cast(list[str], normalized["excluded_terms"])),
        )
    except ScreeningProfileError as error:
        raise PolicyValidationError(str(error)) from error


def _text_values(value: object, field: str) -> list[str]:
    if not isinstance(value, list):
        raise PolicyValidationError(f"{field} must be an array")
    values = cast(list[object], value)
    if len(values) > 100:
        raise PolicyValidationError(f"{field} must contain at most 100 entries")
    normalized = [
        normalize_search_text(_bounded_text(item, field, 500)) for item in values
    ]
    if len(set(normalized)) != len(normalized):
        raise PolicyValidationError(f"{field} contains duplicates")
    return normalized


def _basis_points(value: object, field: str) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 <= value <= 10_000
    ):
        raise PolicyValidationError(f"{field} must be between 0 and 10000")
    return value


def _bounded_text(
    value: object, field: str, limit: int, *, allow_empty: bool = False
) -> str:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not allow_empty and not value.strip())
    ):
        raise PolicyValidationError(f"{field} is invalid")
    return value.strip()


def _action(value: object, field: str) -> str:
    if value not in {"EXPLORE", "RECHECK", "SKIP"}:
        raise PolicyValidationError(f"{field} must be EXPLORE, RECHECK, or SKIP")
    return str(value)


def content_age_years(latest_date: str | None) -> int | None:
    if latest_date is None:
        return None
    return max(0, datetime.now(UTC).year - int(latest_date[:4]))
