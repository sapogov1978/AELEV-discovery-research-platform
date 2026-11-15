"""Read-only Policy Management projections and localization requests."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from aelev_contracts.validation import ContractValidationError, validate_event
from sqlalchemy import Connection, Engine, text

from base_screening.policy import (
    INITIAL_POLICY_DEFINITION,
    ExplorationPolicy,
    policy_digest,
    semantic_profile_from_definition,
    validate_policy_definition,
)

CONTENT_SCHEMA = "urn:aelev:topic-declaration:v1"
PUBLISHED_TOPIC = "policy.published.v3"
LOCALIZATION_REQUEST_TOPIC = "policy.localization-requests.v3"
LOCALIZATION_RESULT_TOPIC = "policy.localization-results.v3"
PUBLISHED_TOPIC_V4 = "policy.published.v4"
LOCALIZATION_REQUEST_TOPIC_V4 = "policy.localization-requests.v4"
LOCALIZATION_RESULT_TOPIC_V4 = "policy.localization-results.v4"


def digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def translation_units(
    definition: dict[str, object],
) -> tuple[str, list[str], list[str]]:
    """Return the exact ordered strings of a validated topic declaration."""
    normalized = validate_declaration(definition)
    positive = cast(list[str], normalized["positive_terms"])
    negative = cast(list[str], normalized["negative_terms"])
    actions = cast(list[str], normalized.get("target_actions", []))
    return (
        "en",
        [
            "/title",
            "/description",
            *(f"/positive_terms/{index}" for index in range(len(positive))),
            *(f"/negative_terms/{index}" for index in range(len(negative))),
            *(f"/target_actions/{index}" for index in range(len(actions))),
        ],
        [
            str(normalized["title"]),
            str(normalized["description"]),
            *positive,
            *negative,
            *actions,
        ],
    )


def validate_declaration(value: dict[str, object]) -> dict[str, object]:
    """Validate the exact symmetric PMS declaration consumed by this service."""
    fields = set(value)
    base_fields = {
        "title",
        "description",
        "source_language",
        "positive_terms",
        "negative_terms",
    }
    if frozenset(fields) not in {
        frozenset(base_fields),
        frozenset({*base_fields, "target_actions"}),
    }:
        raise ValueError("POLICY_DECLARATION_FIELDS_INVALID")
    if value["source_language"] != "en":
        raise ValueError("POLICY_DECLARATION_SOURCE_LANGUAGE_INVALID")
    title = value["title"]
    description = value["description"]
    positive = value["positive_terms"]
    negative = value["negative_terms"]
    actions = value.get("target_actions")
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(title.strip()) > 300
        or not isinstance(description, str)
        or not description.strip()
        or len(description.strip()) > 4000
    ):
        raise ValueError("POLICY_DECLARATION_TEXT_INVALID")
    if not isinstance(positive, list) or not isinstance(negative, list):
        raise ValueError("POLICY_DECLARATION_TERMS_INVALID")
    if actions is not None and not isinstance(actions, list):
        raise ValueError("POLICY_TARGET_ACTIONS_INVALID")
    positive_items = cast(list[object], positive)
    negative_items = cast(list[object], negative)
    if any(not isinstance(item, str) for item in [*positive_items, *negative_items]):
        raise ValueError("POLICY_DECLARATION_TERMS_INVALID")
    positive_terms = [cast(str, item).strip() for item in positive_items]
    negative_terms = [cast(str, item).strip() for item in negative_items]
    action_items = cast(list[object], actions) if isinstance(actions, list) else []
    if any(not isinstance(item, str) for item in action_items):
        raise ValueError("POLICY_TARGET_ACTIONS_INVALID")
    target_actions = [cast(str, item).strip() for item in action_items]
    if (
        not positive_terms
        or not negative_terms
        or len(positive_terms) > 499
        or len(negative_terms) > 499
        or any(
            not item or len(item) > 12000 for item in [*positive_terms, *negative_terms]
        )
        or len(set(positive_terms)) != len(positive_terms)
        or len(set(negative_terms)) != len(negative_terms)
        or set(positive_terms).intersection(negative_terms)
    ):
        raise ValueError("POLICY_DECLARATION_TERMS_INVALID")
    if actions is not None and (
        not target_actions
        or len(target_actions) > 499
        or any(not item or len(item) > 12000 for item in target_actions)
        or len(set(target_actions)) != len(target_actions)
    ):
        raise ValueError("POLICY_TARGET_ACTIONS_INVALID")
    normalized: dict[str, object] = {
        "title": title.strip(),
        "description": description.strip(),
        "source_language": "en",
        "positive_terms": positive_terms,
        "negative_terms": negative_terms,
    }
    if actions is not None:
        normalized["target_actions"] = target_actions
    if len(translation_units_unchecked(normalized)[1]) > 1000:
        raise ValueError("POLICY_DECLARATION_TOO_MANY_LINES")
    return normalized


def translation_units_unchecked(
    definition: dict[str, object],
) -> tuple[list[str], list[str]]:
    """Build ordered paths and lines after field-level validation."""
    positive = cast(list[str], definition["positive_terms"])
    negative = cast(list[str], definition["negative_terms"])
    actions = cast(list[str], definition.get("target_actions", []))
    return (
        [
            "/title",
            "/description",
            *(f"/positive_terms/{index}" for index in range(len(positive))),
            *(f"/negative_terms/{index}" for index in range(len(negative))),
            *(f"/target_actions/{index}" for index in range(len(actions))),
        ],
        [
            str(definition["title"]),
            str(definition["description"]),
            *positive,
            *negative,
            *actions,
        ],
    )


def validate_localized_declaration(
    value: dict[str, object],
    source: dict[str, object],
) -> dict[str, object]:
    """Validate a line-preserving localization without requiring unique text."""
    normalized_source = validate_declaration(source)
    expected_fields = set(normalized_source)
    if set(value) != expected_fields:
        raise ValueError("POLICY_LOCALIZATION_FIELDS_INVALID")
    if value["source_language"] != normalized_source["source_language"]:
        raise ValueError("POLICY_LOCALIZATION_SOURCE_LANGUAGE_INVALID")

    title = value["title"]
    description = value["description"]
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(title.strip()) > 48000
        or not isinstance(description, str)
        or not description.strip()
        or len(description.strip()) > 48000
    ):
        raise ValueError("POLICY_LOCALIZATION_TEXT_INVALID")

    normalized: dict[str, object] = {
        "title": title.strip(),
        "description": description.strip(),
        "source_language": normalized_source["source_language"],
    }
    for field in ("positive_terms", "negative_terms", "target_actions"):
        if field not in expected_fields:
            continue
        raw_items = value[field]
        raw_source_items = normalized_source[field]
        if not isinstance(raw_items, list) or not isinstance(raw_source_items, list):
            raise ValueError("POLICY_LOCALIZATION_CARDINALITY_MISMATCH")
        items = cast(list[object], raw_items)
        source_items = cast(list[object], raw_source_items)
        if len(items) != len(source_items) or any(
            not isinstance(item, str) for item in items
        ):
            raise ValueError("POLICY_LOCALIZATION_CARDINALITY_MISMATCH")
        localized_items = [cast(str, item).strip() for item in items]
        if any(not item or len(item) > 48000 for item in localized_items):
            raise ValueError("POLICY_LOCALIZATION_LINE_INVALID")
        normalized[field] = localized_items
    return normalized


def execution_definition(declaration: dict[str, object]) -> dict[str, object]:
    """Adapt a declaration to base-screening-owned execution configuration."""
    normalized = validate_declaration(declaration)
    return validate_policy_definition(
        {
            **INITIAL_POLICY_DEFINITION,
            "name": normalized["title"],
            "description": normalized["description"],
            "subject_profile": {
                "source_language": "en",
                "subject_area": normalized["description"],
                "positive_terms": normalized["positive_terms"],
                "excluded_terms": normalized["negative_terms"],
                "excluded_topics": [],
                "minimum_subject_similarity_bps": 10000,
                "excluded_topic_similarity_bps": 10000,
            },
        }
    )


def _replace_pointer(document: dict[str, Any], pointer: str, value: str) -> None:
    parts = [
        part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")
    ]
    current: object = document
    for part in parts[:-1]:
        if isinstance(current, list):
            current = cast(list[object], current)[int(part)]
        elif isinstance(current, dict):
            current = cast(dict[str, object], current)[part]
        else:
            raise ValueError("POLICY_LOCALIZATION_POINTER_INVALID")
    last = parts[-1]
    if isinstance(current, list):
        cast(list[object], current)[int(last)] = value
    elif isinstance(current, dict):
        cast(dict[str, object], current)[last] = value
    else:
        raise ValueError("POLICY_LOCALIZATION_POINTER_INVALID")


def apply_localization(
    definition: dict[str, object], paths: list[str], lines: list[str]
) -> dict[str, object]:
    if len(paths) != len(lines):
        raise ValueError("POLICY_LOCALIZATION_CARDINALITY_MISMATCH")
    source = validate_declaration(definition)
    localized = cast(dict[str, Any], copy.deepcopy(source))
    for path, line in zip(paths, lines, strict=True):
        if not line:
            raise ValueError("POLICY_LOCALIZATION_EMPTY_LINE")
        _replace_pointer(localized, path, line)
    return validate_localized_declaration(localized, source)


def parse_event(raw: bytes, name: str, expected_type: str) -> dict[str, Any]:
    try:
        payload = cast(dict[str, Any], json.loads(raw))
        validate_event(name, payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ContractValidationError) as error:
        raise ValueError("POLICY_EVENT_INVALID") from error
    if payload.get("type") != expected_type:
        raise ValueError("POLICY_EVENT_TYPE_INVALID")
    return payload


def _inbox(
    connection: Connection,
    payload: dict[str, Any],
    raw: bytes,
    *,
    topic: str,
    partition: int,
    offset: int,
) -> bool:
    event_digest = digest(raw)
    previous = connection.execute(
        text(
            "SELECT payload_digest FROM policy_projection_inbox "
            "WHERE event_source=:source AND event_id=:id"
        ),
        {"source": payload["source"], "id": payload["id"]},
    ).scalar_one_or_none()
    if previous is not None:
        if previous != event_digest:
            raise ValueError("POLICY_EVENT_ID_CONFLICT")
        return False
    connection.execute(
        text("""
            INSERT INTO policy_projection_inbox(
                event_source,event_id,payload_digest,payload,topic,
                kafka_partition,kafka_offset
            ) VALUES(:source,:id,:digest,:payload,:topic,:partition,:offset)
        """),
        {
            "source": payload["source"],
            "id": payload["id"],
            "digest": event_digest,
            "payload": raw,
            "topic": topic,
            "partition": partition,
            "offset": offset,
        },
    )
    return True


def accept_policy_published(
    engine: Engine, raw: bytes, *, topic: str, partition: int, offset: int
) -> None:
    if topic not in {PUBLISHED_TOPIC, PUBLISHED_TOPIC_V4}:
        raise ValueError("POLICY_TOPIC_INVALID")
    major = 4 if topic == PUBLISHED_TOPIC_V4 else 3
    payload = parse_event(
        raw,
        f"PolicyPublishedV{major}",
        f"com.aelev.policy-published.v{major}",
    )
    data = cast(dict[str, Any], payload["data"])
    declaration = validate_declaration(
        {
            "title": data["title"],
            "description": data["description"],
            "source_language": data["source_language"],
            "positive_terms": data["positive_terms"],
            "negative_terms": data["negative_terms"],
            **({"target_actions": data["target_actions"]} if major == 4 else {}),
        }
    )
    source_language, paths, lines = translation_units(declaration)
    definition = execution_definition(declaration)
    policy_ref = str(data["policy_ref"])
    canonical = json.dumps(
        declaration,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    definition_digest = policy_digest(definition)
    with engine.begin() as connection:
        if not _inbox(
            connection,
            payload,
            raw,
            topic=topic,
            partition=partition,
            offset=offset,
        ):
            return
        if policy_ref != digest(canonical):
            raise ValueError("POLICY_REF_DIGEST_MISMATCH")
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope))"),
            {"scope": "aelev-crawler-exploration-policy"},
        )
        existing_snapshot = (
            connection.execute(
                text(
                    "SELECT definition,line_paths,lines FROM "
                    "policy_snapshot_projection "
                    "WHERE policy_ref=:ref FOR UPDATE"
                ),
                {"ref": policy_ref},
            )
            .mappings()
            .one_or_none()
        )
        if existing_snapshot is not None and (
            existing_snapshot["definition"] != declaration
            or existing_snapshot["line_paths"] != paths
            or existing_snapshot["lines"] != lines
        ):
            raise ValueError("POLICY_REF_CONTENT_CONFLICT")
        connection.execute(
            text(
                "UPDATE policy_snapshot_projection SET state='RETIRED' "
                "WHERE state='ACTIVE' AND policy_ref<>:ref"
            ),
            {"ref": policy_ref},
        )
        connection.execute(
            text("""
                INSERT INTO policy_snapshot_projection(
                    policy_ref,content_schema,source_language,definition,
                    line_paths,lines,publication_id,activated_at,state,event_digest
                ) VALUES(
                    :ref,:schema,:language,CAST(:definition AS jsonb),
                    CAST(:paths AS jsonb),CAST(:lines AS jsonb),:publication,
                    :activated,'ACTIVE',:event_digest
                ) ON CONFLICT(policy_ref) DO UPDATE SET
                    publication_id=EXCLUDED.publication_id,
                    activated_at=EXCLUDED.activated_at,
                    state='ACTIVE',event_digest=EXCLUDED.event_digest
            """),
            {
                "ref": policy_ref,
                "schema": CONTENT_SCHEMA,
                "language": source_language,
                "definition": json.dumps(declaration, ensure_ascii=False),
                "paths": json.dumps(paths, ensure_ascii=False),
                "lines": json.dumps(lines, ensure_ascii=False),
                "publication": data["publication_id"],
                "activated": data["activated_at"],
                "event_digest": digest(raw),
            },
        )
        local = (
            connection.execute(
                text(
                    "SELECT policy_id,version,pms_policy_ref,state FROM "
                    "exploration_policy "
                    "WHERE definition_digest=:digest FOR UPDATE"
                ),
                {"digest": definition_digest},
            )
            .mappings()
            .one_or_none()
        )
        if local is None:
            local_policy_id = policy_ref
            local_version = 1
            connection.execute(
                text("""
                    INSERT INTO exploration_policy(
                        policy_id,version,state,definition,definition_digest,
                        pms_policy_ref,created_by,validated_at,activated_at,activated_by
                    ) VALUES(
                        :id,1,'RETIRED',CAST(:definition AS jsonb),:digest,:ref,
                        'policy-management',:activated,:activated,'policy-management'
                    )
                """),
                {
                    "id": local_policy_id,
                    "definition": json.dumps(definition, ensure_ascii=False),
                    "digest": definition_digest,
                    "ref": policy_ref,
                    "activated": data["activated_at"],
                },
            )
        else:
            local_policy_id = str(local["policy_id"])
            local_version = int(local["version"])
            connection.execute(
                text(
                    "UPDATE exploration_policy SET pms_policy_ref=:ref "
                    "WHERE policy_id=:id AND version=:version"
                ),
                {"ref": policy_ref, "id": local_policy_id, "version": local_version},
            )
        was_active = connection.execute(
            text(
                "SELECT state='ACTIVE' FROM exploration_policy "
                "WHERE policy_id=:id AND version=:version"
            ),
            {"id": local_policy_id, "version": local_version},
        ).scalar_one()
        connection.execute(
            text("UPDATE exploration_policy SET state='RETIRED' WHERE state='ACTIVE'")
        )
        connection.execute(
            text("""
                UPDATE exploration_policy SET state='ACTIVE',activated_at=:activated,
                    activated_by='policy-management'
                WHERE policy_id=:id AND version=:version
            """),
            {
                "id": local_policy_id,
                "version": local_version,
                "activated": data["activated_at"],
            },
        )
        if not was_active:
            connection.execute(
                text("""
                    INSERT INTO exploration_policy_application(
                        application_id,policy_id,version,state
                    ) VALUES(:application,:id,:version,'PENDING')
                """),
                {
                    "application": str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            "urn:aelev:pms-policy-application:"
                            + str(data["publication_id"]),
                        )
                    ),
                    "id": local_policy_id,
                    "version": local_version,
                },
            )


def accept_localization_provided(
    engine: Engine, raw: bytes, *, topic: str, partition: int, offset: int
) -> None:
    if topic not in {LOCALIZATION_RESULT_TOPIC, LOCALIZATION_RESULT_TOPIC_V4}:
        raise ValueError("POLICY_TOPIC_INVALID")
    major = 4 if topic == LOCALIZATION_RESULT_TOPIC_V4 else 3
    payload = parse_event(
        raw,
        f"PolicyLocalizationProvidedV{major}",
        f"com.aelev.policy-localization-provided.v{major}",
    )
    data = cast(dict[str, Any], payload["data"])
    policy_ref = str(data["policy_ref"])
    with engine.begin() as connection:
        snapshot = (
            connection.execute(
                text(
                    "SELECT definition,line_paths FROM policy_snapshot_projection "
                    "WHERE policy_ref=:ref"
                ),
                {"ref": policy_ref},
            )
            .mappings()
            .one_or_none()
        )
        if snapshot is None:
            raise ValueError("POLICY_LOCALIZATION_SNAPSHOT_MISSING")
        definition = validate_declaration(dict(snapshot["definition"]))
        _, paths, _ = translation_units(definition)
        localized_payload = {
            "title": data["title"],
            "description": data["description"],
            "source_language": data["source_language"],
            "positive_terms": data["positive_terms"],
            "negative_terms": data["negative_terms"],
            **({"target_actions": data["target_actions"]} if major == 4 else {}),
        }
        localized = (
            validate_localized_declaration(localized_payload, definition)
            if data["status"] == "READY"
            else None
        )
        lines = (
            translation_units_unchecked(localized)[1] if localized is not None else []
        )
        if paths != snapshot["line_paths"]:
            raise ValueError("POLICY_LOCALIZATION_PATH_MISMATCH")
        if not _inbox(
            connection,
            payload,
            raw,
            topic=topic,
            partition=partition,
            offset=offset,
        ):
            return
        state = str(data["status"])
        connection.execute(
            text("""
                INSERT INTO policy_localization_projection(
                    policy_ref,target_language,state,line_paths,lines,
                    localization_ref,error_code,event_digest
                ) VALUES(
                    :ref,:language,:state,CAST(:paths AS jsonb),CAST(:lines AS jsonb),
                    :localization_ref,:error,:digest
                ) ON CONFLICT(policy_ref,target_language) DO UPDATE SET
                    state=EXCLUDED.state,line_paths=EXCLUDED.line_paths,
                    lines=EXCLUDED.lines,localization_ref=EXCLUDED.localization_ref,
                    error_code=EXCLUDED.error_code,event_digest=EXCLUDED.event_digest,
                    updated_at=now()
            """),
            {
                "ref": policy_ref,
                "language": data["target_language"],
                "state": state,
                "paths": json.dumps(paths, ensure_ascii=False),
                "lines": json.dumps(lines, ensure_ascii=False),
                "localization_ref": data["localization_ref"],
                "error": data["error_code"],
                "digest": digest(raw),
            },
        )
        local = (
            connection.execute(
                text(
                    "SELECT policy_id,version FROM exploration_policy "
                    "WHERE pms_policy_ref=:ref"
                ),
                {"ref": policy_ref},
            )
            .mappings()
            .one()
        )
        local_definition = connection.execute(
            text(
                "SELECT definition FROM exploration_policy "
                "WHERE policy_id=:id AND version=:version"
            ),
            {"id": local["policy_id"], "version": local["version"]},
        ).scalar_one()
        source_profile = semantic_profile_from_definition(dict(local_definition))
        if source_profile is not None:
            localized_profile: dict[str, object] | None = (
                {
                    "subject_area": localized["description"],
                    "positive_terms": cast(list[str], localized["positive_terms"]),
                    "excluded_terms": cast(list[str], localized["negative_terms"]),
                    "excluded_topics": cast(list[str], []),
                }
                if localized is not None
                else None
            )
            connection.execute(
                text("""
                    INSERT INTO localized_subject_profile(
                        policy_id,version,language,state,source_profile_ref,
                        translator_ref,localized_profile,localization_ref,
                        request_payload,response_payload,error_code,next_attempt_at
                    ) VALUES(
                        :id,:version,:language,:state,:source_ref,'policy-management',
                        CAST(:profile AS jsonb),:localization_ref,
                        CAST(:request AS jsonb),CAST(:response AS jsonb),:error,now()
                    ) ON CONFLICT(policy_id,version,language) DO UPDATE SET
                        state=EXCLUDED.state,translator_ref=EXCLUDED.translator_ref,
                        localized_profile=EXCLUDED.localized_profile,
                        localization_ref=EXCLUDED.localization_ref,
                        response_payload=EXCLUDED.response_payload,
                        error_code=EXCLUDED.error_code,worker_id=NULL,
                        lease_expires_at=NULL,updated_at=now()
                """),
                {
                    "id": local["policy_id"],
                    "version": local["version"],
                    "language": data["target_language"],
                    "state": state,
                    "source_ref": source_profile.reference,
                    "profile": json.dumps(localized_profile, ensure_ascii=False)
                    if localized_profile is not None
                    else None,
                    "localization_ref": data["localization_ref"],
                    "request": json.dumps(
                        {"policy_ref": policy_ref, "purpose": "SUBJECT"},
                        ensure_ascii=False,
                    ),
                    "response": json.dumps(data, ensure_ascii=False),
                    "error": data["error_code"] or None,
                },
            )
            if state == "READY":
                from base_screening.repository import Repository

                Repository.reschedule_localization_waiters(
                    connection,
                    policy_id=str(local["policy_id"]),
                    version=int(local["version"]),
                    language=str(data["target_language"]),
                )


def _localization_request_exists(
    connection: Connection, *, event_id: str, target_language: str, major: int
) -> bool:
    previous = (
        connection.execute(
            text("SELECT payload,payload_digest FROM outbox_event WHERE event_id=:id"),
            {"id": event_id},
        )
        .mappings()
        .one_or_none()
    )
    if previous is not None:
        previous_raw = bytes(previous["payload"])
        if previous["payload_digest"] != digest(previous_raw):
            raise RuntimeError("PMS_LOCALIZATION_REQUEST_DIGEST_INVALID")
        previous_event = parse_event(
            previous_raw,
            f"PolicyLocalizationRequestedV{major}",
            f"com.aelev.policy-localization-requested.v{major}",
        )
        previous_data = cast(dict[str, object], previous_event["data"])
        if (
            previous_event["id"] != event_id
            or previous_data["request_id"] != event_id
            or previous_data["target_language"] != target_language
            or previous_data["requested_by"] != "service:base-screening"
        ):
            raise RuntimeError("PMS_LOCALIZATION_REQUEST_CONFLICT")
        return True
    return False


def enqueue_localization_request(
    connection: Connection, policy: ExplorationPolicy, target_language: str
) -> None:
    if policy.pms_policy_ref is None:
        raise RuntimeError("PMS_POLICY_PROJECTION_REQUIRED")
    snapshot = connection.execute(
        text("SELECT definition FROM policy_snapshot_projection WHERE policy_ref=:ref"),
        {"ref": policy.pms_policy_ref},
    ).scalar_one_or_none()
    if snapshot is None:
        raise RuntimeError("PMS_POLICY_PROJECTION_REQUIRED")
    major = 4 if "target_actions" in dict(snapshot) else 3
    request_topic = (
        LOCALIZATION_REQUEST_TOPIC_V4 if major == 4 else LOCALIZATION_REQUEST_TOPIC
    )
    request_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"urn:aelev:pms-localization-v{major}:"
            f"{policy.pms_policy_ref}:{target_language}",
        )
    )
    event_id = request_id
    if _localization_request_exists(
        connection,
        event_id=event_id,
        target_language=target_language,
        major=major,
    ):
        return
    timestamp = datetime.now(UTC).isoformat()
    event: dict[str, object] = {
        "specversion": "1.0",
        "id": event_id,
        "source": "urn:aelev:base-screening",
        "type": f"com.aelev.policy-localization-requested.v{major}",
        "time": timestamp,
        "subject": "policy/" + policy.pms_policy_ref,
        "datacontenttype": "application/json",
        "dataschema": "https://schemas.aelev.dev/events/v1#/$defs/"
        f"PolicyLocalizationRequestedV{major}",
        "correlationid": request_id,
        "causationid": request_id,
        "traceparent": "00-"
        + hashlib.sha256(request_id.encode()).hexdigest()[:32]
        + "-0000000000000001-01",
        "data": {
            "recorded_at": timestamp,
            "schema_version": f"{major}.0.0",
            "provenance": {
                "owner_context": "WEB_DISCOVERY_CRAWLER",
                "producer_id": "base-screening",
                "producer_version": "0.1.0",
                "input_refs": [{"id": policy.pms_policy_ref, "version": "1"}],
            },
            "request_id": request_id,
            "target_language": target_language,
            "requested_by": "service:base-screening",
        },
    }
    validate_event(f"PolicyLocalizationRequestedV{major}", event)
    raw = json.dumps(
        event, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    event_digest = digest(raw)
    inserted = connection.execute(
        text("""
            INSERT INTO outbox_event(
                event_id,event_type,topic,partition_key,payload_digest,payload
            ) VALUES(:id,:type,:topic,:key,:digest,:payload)
            ON CONFLICT(event_id) DO NOTHING
            RETURNING event_id
        """),
        {
            "id": event_id,
            "type": event["type"],
            "topic": request_topic,
            "key": request_id,
            "digest": event_digest,
            "payload": raw,
        },
    ).scalar_one_or_none()
    if inserted is None and not _localization_request_exists(
        connection,
        event_id=event_id,
        target_language=target_language,
        major=major,
    ):
        raise RuntimeError("PMS_LOCALIZATION_REQUEST_CONFLICT")
