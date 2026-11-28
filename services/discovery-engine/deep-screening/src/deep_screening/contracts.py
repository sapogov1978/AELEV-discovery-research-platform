"""Exact Deep Screening Kafka and model-domain contracts."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import cast
from urllib.parse import unquote, urlsplit, urlunsplit

ACCEPTED_TOPIC = "discovery.advance-screening.site-accepted.v1"
REVOKED_TOPIC = "discovery.advance-screening.site-acceptance-revoked.v1"
SCOPE_TOPIC = "discovery.scope-mode.v1"
USER_ADMITTED_TOPIC = "discovery.user-domain-list-admissions.v1"
USER_REVOKED_TOPIC = "discovery.user-domain-list-revocations.v1"
SCOPE_V2_TOPIC = "discovery.scope-mode.v2"
USER_TARGET_ADMITTED_TOPIC = "discovery.user-research-target-admissions.v2"
USER_TARGET_REVOKED_TOPIC = "discovery.user-research-target-revocations.v2"
PACKAGE_TOPIC = "discovery.sensor-surface-packages.v5"
PACKAGE_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v5"
PACKAGE_V4_TOPIC = "discovery.sensor-surface-packages.v4"
PACKAGE_V4_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v4"
PACKAGE_V1_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v1"
PACKAGE_V2_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v2"
PACKAGE_V3_REVOKED_TOPIC = "discovery.sensor-surface-package-revocations.v3"
ACCEPTED_TYPE = "com.aelev.advance-screening-site-accepted.v1"
REVOKED_TYPE = "com.aelev.advance-screening-site-acceptance-revoked.v1"
SCOPE_TYPE = "com.aelev.discovery-scope-mode-changed.v1"
USER_ADMITTED_TYPE = "com.aelev.user-domain-list-entry-admitted.v1"
USER_REVOKED_TYPE = "com.aelev.user-domain-list-entry-revoked.v1"
SCOPE_V2_TYPE = "com.aelev.discovery-scope-mode-changed.v2"
USER_TARGET_ADMITTED_TYPE = "com.aelev.user-research-target-admitted.v2"
USER_TARGET_REVOKED_TYPE = "com.aelev.user-research-target-revoked.v2"
PACKAGE_TYPE = "com.aelev.sensor-surface-package-published.v5"
PACKAGE_REVOKED_TYPE = "com.aelev.sensor-surface-package-revoked.v5"
PACKAGE_V4_TYPE = "com.aelev.sensor-surface-package-published.v4"
PACKAGE_V4_REVOKED_TYPE = "com.aelev.sensor-surface-package-revoked.v4"
PACKAGE_V1_TYPE = "com.aelev.sensor-surface-package-published.v1"
PACKAGE_V1_REVOKED_TYPE = "com.aelev.sensor-surface-package-revoked.v1"
PACKAGE_V2_TYPE = "com.aelev.sensor-surface-package-published.v2"
PACKAGE_V2_REVOKED_TYPE = "com.aelev.sensor-surface-package-revoked.v2"
PACKAGE_V3_TYPE = "com.aelev.sensor-surface-package-published.v3"
PACKAGE_V3_REVOKED_TYPE = "com.aelev.sensor-surface-package-revoked.v3"
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_EVENT_BYTES = 1_048_576
MAX_LOCATIONS = 128
SEMANTIC_PROFILE = "sensor-surface-evidence-v2"
PROOF_KINDS = frozenset({"UPDATE_CONTINUITY", "AVAILABLE_INTERACTION"})
ROLE_PROOFS = {
    "SENSOR": frozenset({"UPDATE_CONTINUITY"}),
    "ACTOR": frozenset({"AVAILABLE_INTERACTION"}),
    "BOTH": PROOF_KINDS,
}
MAX_PROOFS = 8
MAX_PROOF_EXPLANATION = 1000


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def encode(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _text(value: object, code: str, *, maximum: int = 1000) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(code)
    return value


def _sha256(value: object, code: str) -> str:
    result = _text(value, code, maximum=71)
    if not SHA256.fullmatch(result):
        raise ValueError(code)
    return result


def root_url(value: object) -> str:
    raw = _text(value, "DSS_SITE_URL_INVALID", maximum=2048)
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("DSS_SITE_URL_INVALID")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    port = parsed.port
    if (parsed.scheme == "https" and port == 443) or (
        parsed.scheme == "http" and port == 80
    ):
        port = None
    authority = host if port is None else f"{host}:{port}"
    return urlunsplit((parsed.scheme, authority, "/", "", ""))


def normalize_location_url(value: object, site_url: str) -> str:
    raw = _text(value, "DSS_LOCATION_URL_INVALID", maximum=4096)
    parsed = urlsplit(raw)
    root = urlsplit(site_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.scheme != root.scheme
        or parsed.hostname.lower() != root.hostname
        or parsed.port != root.port
    ):
        raise ValueError("DSS_LOCATION_OUTSIDE_SITE")
    path = parsed.path or "/"
    if any(segment in {".", ".."} for segment in unquote(path).split("/")):
        raise ValueError("DSS_LOCATION_URL_INVALID")
    normalized = urlunsplit(
        (parsed.scheme, parsed.netloc.lower(), path, parsed.query, "")
    )
    if not target_contains(normalized, site_url):
        raise ValueError("DSS_LOCATION_OUTSIDE_TARGET")
    return normalized


def target_url(value: object, origin_url: str) -> str:
    """Normalize an exact target while retaining the origin as security boundary."""
    return normalize_location_url(value, origin_url)


def target_contains(url: str, exact_target_url: str) -> bool:
    """Return whether a URL belongs to the exact target path, not a sibling path."""
    target = urlsplit(exact_target_url)
    candidate = urlsplit(url)
    if (candidate.scheme, candidate.netloc) != (target.scheme, target.netloc):
        return False
    target_path = target.path or "/"
    if target_path == "/":
        return True
    prefix = target_path.rstrip("/")
    return candidate.path == target_path or candidate.path.startswith(prefix + "/")


def parse_advance_event(raw: bytes) -> tuple[str, str, dict[str, object]]:
    if not raw or len(raw) > MAX_EVENT_BYTES:
        raise ValueError("DSS_ADVANCE_EVENT_SIZE_INVALID")
    try:
        loaded: object = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("DSS_ADVANCE_EVENT_INVALID") from error
    if not isinstance(loaded, dict):
        raise ValueError("DSS_ADVANCE_EVENT_INVALID")
    event = cast(dict[str, object], loaded)
    if event.get("specversion") != "1.0":
        raise ValueError("DSS_ADVANCE_EVENT_VERSION_INVALID")
    event_id = _text(event.get("id"), "DSS_ADVANCE_EVENT_ID_INVALID", maximum=200)
    if event.get("source") != "urn:aelev:advance-screening":
        raise ValueError("DSS_ADVANCE_EVENT_SOURCE_INVALID")
    event_type = _text(event.get("type"), "DSS_ADVANCE_EVENT_TYPE_INVALID")
    if event_type not in {ACCEPTED_TYPE, REVOKED_TYPE}:
        raise ValueError("DSS_ADVANCE_EVENT_TYPE_INVALID")
    loaded_data = event.get("data")
    if not isinstance(loaded_data, dict):
        raise ValueError("DSS_ADVANCE_EVENT_DATA_INVALID")
    data = cast(dict[str, object], loaded_data)
    _text(data.get("acceptance_id"), "DSS_ACCEPTANCE_ID_INVALID", maximum=240)
    _sha256(data.get("site_id"), "DSS_SITE_ID_INVALID")
    _sha256(data.get("policy_ref"), "DSS_POLICY_REF_INVALID")
    if event.get("subject") != data["site_id"]:
        raise ValueError("DSS_ADVANCE_EVENT_SUBJECT_INVALID")
    if event_type == ACCEPTED_TYPE:
        data["site_url"] = root_url(data.get("site_url"))
        _text(data.get("source_job_id"), "DSS_SOURCE_JOB_ID_INVALID", maximum=240)
        _text(data.get("frontier_id"), "DSS_FRONTIER_ID_INVALID", maximum=240)
    elif data.get("reason") != "UPSTREAM_INTENT_CANCELLED":
        raise ValueError("DSS_REVOCATION_REASON_INVALID")
    return event_id, event_type, data


def parse_scope_event(raw: bytes) -> tuple[str, str, dict[str, object]]:
    """Validate a discovery-scope mode or user-list event."""
    if not raw or len(raw) > MAX_EVENT_BYTES:
        raise ValueError("DSS_SCOPE_EVENT_SIZE_INVALID")
    try:
        loaded: object = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("DSS_SCOPE_EVENT_INVALID") from error
    if not isinstance(loaded, dict):
        raise ValueError("DSS_SCOPE_EVENT_INVALID")
    event = cast(dict[str, object], loaded)
    if event.get("specversion") != "1.0":
        raise ValueError("DSS_SCOPE_EVENT_VERSION_INVALID")
    if event.get("source") != "urn:aelev:discovery-scope":
        raise ValueError("DSS_SCOPE_EVENT_SOURCE_INVALID")
    event_id = _text(event.get("id"), "DSS_SCOPE_EVENT_ID_INVALID", maximum=200)
    event_type = _text(event.get("type"), "DSS_SCOPE_EVENT_TYPE_INVALID")
    if event_type not in {
        SCOPE_TYPE,
        USER_ADMITTED_TYPE,
        USER_REVOKED_TYPE,
        SCOPE_V2_TYPE,
        USER_TARGET_ADMITTED_TYPE,
        USER_TARGET_REVOKED_TYPE,
    }:
        raise ValueError("DSS_SCOPE_EVENT_TYPE_INVALID")
    loaded_data = event.get("data")
    if not isinstance(loaded_data, dict):
        raise ValueError("DSS_SCOPE_EVENT_DATA_INVALID")
    data = cast(dict[str, object], loaded_data)
    revision = data.get("scope_revision")
    list_version = data.get("list_version")
    if (
        not isinstance(revision, int)
        or isinstance(revision, bool)
        or revision < 1
        or not isinstance(list_version, int)
        or isinstance(list_version, bool)
        or list_version < 1
    ):
        raise ValueError("DSS_SCOPE_REVISION_INVALID")
    if event_type in {SCOPE_TYPE, SCOPE_V2_TYPE}:
        if data.get("scope_id") != "discovery" or event.get("subject") != "discovery":
            raise ValueError("DSS_SCOPE_ID_INVALID")
        if data.get("mode") not in {
            "INTERNET",
            "USER_LIST",
            "INTERNET_AND_USER_LIST",
        }:
            raise ValueError("DSS_SCOPE_MODE_INVALID")
        entry_count = data.get("entry_count")
        if (
            not isinstance(entry_count, int)
            or isinstance(entry_count, bool)
            or entry_count < 0
            or entry_count > 100_000
        ):
            raise ValueError("DSS_SCOPE_ENTRY_COUNT_INVALID")
        _sha256(data.get("list_digest"), "DSS_SCOPE_LIST_DIGEST_INVALID")
        return event_id, event_type, data
    _text(data.get("admission_id"), "DSS_SCOPE_ADMISSION_ID_INVALID", maximum=240)
    _text(data.get("entry_id"), "DSS_SCOPE_ENTRY_ID_INVALID", maximum=240)
    _sha256(data.get("list_digest"), "DSS_SCOPE_LIST_DIGEST_INVALID")
    if event_type in {USER_TARGET_ADMITTED_TYPE, USER_TARGET_REVOKED_TYPE}:
        _sha256(data.get("target_id"), "DSS_SCOPE_TARGET_ID_INVALID")
        _sha256(data.get("origin_id"), "DSS_SCOPE_ORIGIN_ID_INVALID")
        if event.get("subject") != data["target_id"]:
            raise ValueError("DSS_SCOPE_SUBJECT_INVALID")
    else:
        _sha256(data.get("site_id"), "DSS_SCOPE_SITE_ID_INVALID")
        data.setdefault("target_id", data["site_id"])
        data.setdefault("origin_id", data["site_id"])
        if event.get("subject") != data["site_id"]:
            raise ValueError("DSS_SCOPE_SUBJECT_INVALID")
    if event_type in {USER_ADMITTED_TYPE, USER_TARGET_ADMITTED_TYPE}:
        if event_type == USER_TARGET_ADMITTED_TYPE:
            data["origin_url"] = root_url(data.get("origin_url"))
            data["target_url"] = target_url(data.get("target_url"), data["origin_url"])
            if data.get("target_kind") not in {"ORIGIN", "EXACT_URL"}:
                raise ValueError("DSS_SCOPE_TARGET_KIND_INVALID")
            data.setdefault("site_id", data["origin_id"])
            data.setdefault("site_url", data["origin_url"])
        else:
            data["site_url"] = root_url(data.get("site_url"))
            data.setdefault("target_url", data["site_url"])
            data.setdefault("origin_url", data["site_url"])
            data.setdefault("target_kind", "ORIGIN")
        if data.get("override_previous_stages") is not True:
            raise ValueError("DSS_SCOPE_OVERRIDE_INVALID")
    elif data.get("reason") not in {
        "REMOVED_FROM_LIST",
        "LIST_REPLACED",
        "SCOPE_DISABLED",
    }:
        raise ValueError("DSS_SCOPE_REVOCATION_REASON_INVALID")
    return event_id, event_type, data


def validate_operator_output(value: object, *, site_url: str) -> dict[str, object]:
    """Validate a human verdict and guidance without creating model evidence."""
    if not isinstance(value, dict):
        raise ValueError("DSS_OPERATOR_DECISION_INVALID")
    decision = cast(dict[str, object], value)
    action = decision.get("action")
    if action not in {"SUITABLE", "UNSUITABLE"}:
        raise ValueError("DSS_OPERATOR_ACTION_INVALID")
    reason = _text(decision.get("reason"), "DSS_OPERATOR_REASON_INVALID", maximum=160)
    comment_value = decision.get("comment", "")
    if not isinstance(comment_value, str) or len(comment_value) > 2000:
        raise ValueError("DSS_OPERATOR_COMMENT_INVALID")
    raw_locations = decision.get("locations", [])
    if not isinstance(raw_locations, list):
        raise ValueError("DSS_OPERATOR_LOCATIONS_INVALID")
    location_values = cast(list[object], raw_locations)
    if len(location_values) > MAX_LOCATIONS:
        raise ValueError("DSS_OPERATOR_LOCATIONS_INVALID")
    guidance_urls: list[dict[str, object]] = []
    seen: set[str] = set()
    for position, raw in enumerate(location_values):
        if not isinstance(raw, dict):
            raise ValueError("DSS_OPERATOR_LOCATION_INVALID")
        item = cast(dict[str, object], raw)
        kind = item.get("kind")
        if kind not in {None, "", "SECTION", "PAGE"}:
            raise ValueError("DSS_OPERATOR_LOCATION_KIND_INVALID")
        url = normalize_location_url(item.get("url"), site_url)
        if url in seen:
            raise ValueError("DSS_OPERATOR_LOCATION_DUPLICATE")
        seen.add(url)
        description = _text(
            item.get("semantic_role"),
            "DSS_OPERATOR_LOCATION_ROLE_INVALID",
            maximum=160,
        )
        guidance_url: dict[str, object] = {
            "url": url,
            "description": description,
        }
        if kind:
            guidance_url["content_shape_hint"] = kind
        guidance_url["position"] = position
        guidance_urls.append(guidance_url)
    if action != "SUITABLE" and guidance_urls:
        raise ValueError("DSS_OPERATOR_NON_SUITABLE_WITH_LOCATIONS")
    unknown_scope = _text(
        decision.get("unknown_scope"),
        "DSS_OPERATOR_UNKNOWN_SCOPE_INVALID",
        maximum=2000,
    )
    return {
        "decision": action,
        "reason": reason,
        "comment": comment_value,
        "guidance": {
            "urls": guidance_urls,
            "notes": comment_value,
            "unknown_scope": unknown_scope,
        },
    }


def _proofs(value: object, *, site_url: str, role: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ValueError("DSS_MODEL_ROLE_PROOF_MISSING")
    values = cast(list[object], value)
    if not 1 <= len(values) <= MAX_PROOFS:
        raise ValueError("DSS_MODEL_ROLE_PROOF_MISSING")
    proofs: list[dict[str, object]] = []
    seen: set[bytes] = set()
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("DSS_MODEL_ROLE_PROOF_INVALID")
        proof = cast(dict[str, object], item)
        if set(proof) != {
            "kind",
            "evidence_url",
            "evidence_digest",
            "explanation",
        }:
            raise ValueError("DSS_MODEL_ROLE_PROOF_INVALID")
        kind = proof["kind"]
        if not isinstance(kind, str) or kind not in PROOF_KINDS:
            raise ValueError("DSS_MODEL_ROLE_PROOF_INVALID")
        normalized: dict[str, object] = {
            "kind": kind,
            "evidence_url": normalize_location_url(proof["evidence_url"], site_url),
            "evidence_digest": _sha256(
                proof["evidence_digest"], "DSS_MODEL_EVIDENCE_DIGEST_INVALID"
            ),
            "explanation": _text(
                proof["explanation"],
                "DSS_MODEL_ROLE_PROOF_INVALID",
                maximum=MAX_PROOF_EXPLANATION,
            ),
        }
        if not str(normalized["explanation"]).strip():
            raise ValueError("DSS_MODEL_ROLE_PROOF_INVALID")
        raw = encode(normalized)
        if raw in seen:
            raise ValueError("DSS_MODEL_ROLE_PROOF_DUPLICATE")
        seen.add(raw)
        proofs.append(normalized)
    kinds = {str(proof["kind"]) for proof in proofs}
    if ROLE_PROOFS[role] != frozenset(kinds):
        raise ValueError("DSS_MODEL_ROLE_PROOF_MISSING")
    return proofs


def validate_model_output(
    value: object, *, site_url: str, semantic_profile: str | None = None
) -> dict[str, object]:
    if semantic_profile not in {None, SEMANTIC_PROFILE}:
        raise ValueError("DSS_MODEL_SEMANTIC_PROFILE_INVALID")
    current = semantic_profile == SEMANTIC_PROFILE
    if not isinstance(value, dict):
        raise ValueError("DSS_MODEL_OUTPUT_INVALID")
    output = cast(dict[str, object], value)
    if current and set(output) != {"decision", "candidates", "unknown_scope"}:
        raise ValueError("DSS_MODEL_OUTPUT_INVALID")
    decision = output.get("decision")
    if decision not in {"SUITABLE", "UNSUITABLE", "REVIEW"}:
        raise ValueError("DSS_MODEL_DECISION_INVALID")
    raw_candidates_value = output.get("candidates")
    if raw_candidates_value is None and isinstance(output.get("locations"), list):
        raw_candidates_value = [
            {
                "seed_url": item.get("url"),
                "description": item.get("semantic_role", item.get("description")),
                "access_points": [item],
            }
            for item in cast(list[dict[str, object]], output["locations"])
        ]
    if not isinstance(raw_candidates_value, list):
        raise ValueError("DSS_MODEL_CANDIDATES_INVALID")
    raw_candidates = cast(list[object], raw_candidates_value)
    if len(raw_candidates) > MAX_LOCATIONS:
        raise ValueError("DSS_MODEL_CANDIDATES_INVALID")
    candidates: list[dict[str, object]] = []
    seen_urls: set[str] = set()
    for position, raw_candidate in enumerate(raw_candidates):
        if not isinstance(raw_candidate, dict):
            raise ValueError("DSS_MODEL_CANDIDATE_INVALID")
        candidate = cast(dict[str, object], raw_candidate)
        if current and set(candidate) != {"seed_url", "description", "access_points"}:
            raise ValueError("DSS_MODEL_CANDIDATE_INVALID")
        seed_url = normalize_location_url(candidate.get("seed_url"), site_url)
        description = _text(
            candidate.get("description"),
            "DSS_MODEL_CANDIDATE_DESCRIPTION_INVALID",
            maximum=160,
        )
        raw_points_value = candidate.get("access_points")
        if not isinstance(raw_points_value, list) or not raw_points_value:
            raise ValueError("DSS_MODEL_ACCESS_POINTS_INVALID")
        raw_points = cast(list[object], raw_points_value)
        if current and len(raw_points) > MAX_LOCATIONS:
            raise ValueError("DSS_MODEL_ACCESS_POINTS_INVALID")
        access_points: list[dict[str, object]] = []
        for raw_point in raw_points:
            if not isinstance(raw_point, dict):
                raise ValueError("DSS_MODEL_ACCESS_POINT_INVALID")
            point = cast(dict[str, object], raw_point)
            if current and set(point) != {
                "url",
                "description",
                "evidence_url",
                "evidence_digest",
                "role",
                "proofs",
            }:
                raise ValueError("DSS_MODEL_ACCESS_POINT_INVALID")
            url = normalize_location_url(point.get("url"), site_url)
            point_description = _text(
                point.get("description", point.get("semantic_role")),
                "DSS_MODEL_ACCESS_POINT_DESCRIPTION_INVALID",
                maximum=160,
            )
            evidence_url = normalize_location_url(point.get("evidence_url"), site_url)
            evidence_digest = _sha256(
                point.get("evidence_digest"), "DSS_MODEL_EVIDENCE_DIGEST_INVALID"
            )
            if url in seen_urls:
                raise ValueError("DSS_MODEL_ACCESS_POINT_DUPLICATE")
            seen_urls.add(url)
            normalized_point: dict[str, object] = {
                "url": url,
                "description": point_description,
                "evidence_url": evidence_url,
                "evidence_digest": evidence_digest,
            }
            if current:
                role = point.get("role")
                if not isinstance(role, str) or role not in ROLE_PROOFS:
                    raise ValueError("DSS_MODEL_ACCESS_POINT_ROLE_INVALID")
                normalized_point["role"] = role
                normalized_point["proofs"] = _proofs(
                    point.get("proofs"), site_url=site_url, role=role
                )
            access_points.append(normalized_point)
        candidates.append(
            {
                "candidate_id": "source-candidate:"
                + hashlib.sha256(
                    f"{site_url}\0{position}\0{seed_url}".encode()
                ).hexdigest(),
                "seed_url": seed_url,
                "description": description,
                "grouping_basis": "MODEL_HYPOTHESIS",
                "access_points": access_points,
                "position": position,
            }
        )
    if decision == "SUITABLE" and not candidates:
        raise ValueError("DSS_MODEL_SUITABLE_WITHOUT_CANDIDATES")
    if decision != "SUITABLE" and candidates:
        raise ValueError("DSS_MODEL_NON_SUITABLE_WITH_CANDIDATES")
    unknown_scope = _text(
        output.get("unknown_scope"),
        "DSS_MODEL_UNKNOWN_SCOPE_INVALID",
        maximum=1400 if current else 2000,
    )
    return {
        "decision": decision,
        "candidates": candidates,
        "unknown_scope": unknown_scope,
    }


def cloud_event(event_type: str, subject: str, data: dict[str, object]) -> bytes:
    identity_input = f"{event_type}\0{encode(data).decode()}"
    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, identity_input))
    event = {
        "specversion": "1.0",
        "id": identifier,
        "source": "urn:aelev:deep-screening",
        "type": event_type,
        "time": data.get("recorded_at", now()),
        "subject": subject,
        "datacontenttype": "application/json",
        "dataschema": "https://schemas.aelev.dev/events/v1",
        "correlationid": str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"deep-screening:{subject}")
        ),
        "causationid": str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"deep-screening:{event_type}:{subject}:cause",
            )
        ),
        "traceparent": "00-"
        + hashlib.sha256(f"{event_type}:{subject}".encode()).hexdigest()[:32]
        + "-"
        + hashlib.sha256(identity_input.encode()).hexdigest()[:16]
        + "-01",
        "data": data,
    }
    return encode(event)
