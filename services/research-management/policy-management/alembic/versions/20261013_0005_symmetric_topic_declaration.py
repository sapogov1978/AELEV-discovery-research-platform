"""Replace technical crawler content with a symmetric topic declaration.

Revision ID: 20261013_0005
Revises: 20261013_0004
Create Date: 2026-10-13
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "20261013_0005"
down_revision = "20261013_0004"
branch_labels = None
depends_on = None


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _terms(profile: dict[str, Any], field: str) -> list[tuple[str, str]]:
    value = profile.get(field)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_INVALID_TERMS")
    return [
        (item.strip(), f"/subject_profile/{field}/{index}")
        for index, item in enumerate(value)
    ]


def _unique(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for value, path in items:
        if not value or len(value) > 12000:
            raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_INVALID_TERM")
        if value not in seen:
            seen.add(value)
            result.append((value, path))
    return result


def _normalize(raw: dict[str, Any]) -> tuple[dict[str, object], list[str]]:
    content = raw.get("content")
    if not isinstance(content, dict):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_CONTENT_MISSING")
    profile = content.get("subject_profile")
    if not isinstance(profile, dict) or profile.get("source_language") != "en":
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_PROFILE_INVALID")
    title_path = "/name"
    title = content.get("name", raw.get("title"))
    description = content.get("description", raw.get("description"))
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 300:
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_TITLE_INVALID")
    if (
        not isinstance(description, str)
        or not description.strip()
        or len(description.strip()) > 4000
    ):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_DESCRIPTION_INVALID")
    positive = _unique(_terms(profile, "positive_terms"))
    negative = _unique(
        [*_terms(profile, "excluded_terms"), *_terms(profile, "excluded_topics")]
    )
    if not positive or not negative:
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_ASYMMETRIC")
    if {value for value, _ in positive}.intersection(value for value, _ in negative):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_POLARITY_CONFLICT")
    definition: dict[str, object] = {
        "title": title.strip(),
        "description": description.strip(),
        "source_language": "en",
        "positive_terms": [value for value, _ in positive],
        "negative_terms": [value for value, _ in negative],
    }
    paths = [
        title_path,
        "/description",
        *(path for _, path in positive),
        *(path for _, path in negative),
    ]
    return definition, paths


def _localized_lines(
    old_definition: dict[str, Any], paths: list[str], translated: list[str]
) -> list[str]:
    old_paths = old_definition.get("line_paths")
    if not isinstance(old_paths, list) or len(old_paths) != len(translated):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_LOCALIZATION_INVALID")
    values = dict(zip(old_paths, translated, strict=True))
    try:
        result = [str(values[path]).strip() for path in paths]
    except KeyError as error:
        raise RuntimeError(
            "PMS_TOPIC_DECLARATION_MIGRATION_LOCALIZATION_INCOMPLETE"
        ) from error
    if any(not line for line in result):
        raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_LOCALIZATION_EMPTY")
    return result


def _publication(active: dict[str, Any], sequence: int) -> tuple[str, bytes]:
    policy_ref = str(active["policy_ref"])
    publication_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"policy-publication-v3:{policy_ref}:{sequence}",
        )
    )
    now = datetime.now(UTC).isoformat()
    definition = dict(active["definition"])
    event = {
        "specversion": "1.0",
        "id": publication_id,
        "source": "urn:aelev:policy-management",
        "type": "com.aelev.policy-published.v3",
        "time": now,
        "subject": f"policy/{policy_ref}",
        "datacontenttype": "application/json",
        "dataschema": "https://schemas.aelev.dev/events/v1#/$defs/PolicyPublishedV3",
        "correlationid": publication_id,
        "causationid": publication_id,
        "traceparent": "00-"
        + hashlib.sha256(publication_id.encode()).hexdigest()[:32]
        + "-0000000000000001-01",
        "data": {
            "schema_version": "3.0.0",
            "recorded_at": now,
            "provenance": {
                "owner_context": "POLICY_MANAGEMENT",
                "producer_id": "policy-management",
                "producer_version": "0.1.0",
                "input_refs": [],
            },
            "publication_id": publication_id,
            "policy_ref": policy_ref,
            **definition,
            "activated_at": active["activated_at"].isoformat(),
        },
    }
    return publication_id, _canonical(event)


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE policy_version IN SHARE ROW EXCLUSIVE MODE"))
    rows = connection.execute(
        sa.text("SELECT policy_ref,definition FROM policy_version ORDER BY version")
    ).mappings().all()
    converted: list[tuple[str, str, dict[str, object], list[str], dict[str, Any]]] = []
    new_refs: set[str] = set()
    for row in rows:
        old_definition = dict(row["definition"])
        definition, paths = _normalize(old_definition)
        new_ref = _digest(_canonical(definition))
        if new_ref in new_refs:
            raise RuntimeError("PMS_TOPIC_DECLARATION_MIGRATION_DUPLICATE_VERSION")
        new_refs.add(new_ref)
        converted.append(
            (str(row["policy_ref"]), new_ref, definition, paths, old_definition)
        )

    op.drop_constraint(
        "policy_translation_line_policy_ref_target_language_fkey",
        "policy_translation_line",
        type_="foreignkey",
    )
    op.drop_constraint(
        "policy_localization_policy_ref_fkey",
        "policy_localization",
        type_="foreignkey",
    )

    for old_ref, new_ref, definition, paths, old_definition in converted:
        localizations = connection.execute(
            sa.text("SELECT * FROM policy_localization WHERE policy_ref=:ref"),
            {"ref": old_ref},
        ).mappings().all()
        connection.execute(
            sa.text(
                "UPDATE policy_translation_line "
                "SET policy_ref=:new WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        connection.execute(
            sa.text(
                "UPDATE localization_request SET policy_ref=:new "
                "WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        for localization in localizations:
            language = str(localization["target_language"])
            if localization["state"] == "READY":
                translated = _localized_lines(
                    old_definition, paths, list(localization["translated_lines"] or [])
                )
                localization_ref = _digest(
                    _canonical(
                        {
                            "policy_ref": new_ref,
                            "target_language": language,
                            "lines": translated,
                        }
                    )
                )
                next_attempt = int(localization["current_attempt"]) + 1
                connection.execute(
                    sa.text("""
                        UPDATE policy_localization
                        SET translated_lines=CAST(:lines AS jsonb),
                            localization_ref=:localization_ref,
                            current_attempt=:attempt,updated_at=now()
                        WHERE policy_ref=:old AND target_language=:language
                    """),
                    {
                        "old": old_ref,
                        "language": language,
                        "lines": json.dumps(translated, ensure_ascii=False),
                        "localization_ref": localization_ref,
                        "attempt": next_attempt,
                    },
                )
                for index, (source, target) in enumerate(
                    zip(
                        [
                            str(definition["title"]),
                            str(definition["description"]),
                            *list(definition["positive_terms"]),
                            *list(definition["negative_terms"]),
                        ],
                        translated,
                        strict=True,
                    )
                ):
                    request_id = str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"pms-v3-migration:{new_ref}:{language}:{index}",
                        )
                    )
                    connection.execute(
                        sa.text("""
                            INSERT INTO policy_translation_line(
                                request_id,policy_ref,target_language,line_index,
                                source_digest,state,translated_text,attempt,translator_ref
                            ) VALUES(
                                :request_id,:policy_ref,:language,:line_index,
                                :source_digest,'READY',:translated,:attempt,:translator_ref
                            )
                        """),
                        {
                            "request_id": request_id,
                            "policy_ref": new_ref,
                            "language": language,
                            "line_index": index,
                            "source_digest": _digest(source.encode()),
                            "translated": target,
                            "attempt": next_attempt,
                            "translator_ref": localization["requested_translator_ref"],
                        },
                    )
            else:
                connection.execute(
                    sa.text("""
                        UPDATE policy_translation_line SET state='SUPERSEDED'
                        WHERE policy_ref=:ref AND target_language=:language
                          AND state='PENDING'
                    """),
                    {"ref": new_ref, "language": language},
                )
                connection.execute(
                    sa.text("""
                        UPDATE policy_localization
                        SET state='FAILED',translated_lines=NULL,localization_ref=NULL,
                            error_code='POLICY_DECLARATION_MIGRATED',updated_at=now()
                        WHERE policy_ref=:old AND target_language=:language
                    """),
                    {"old": old_ref, "language": language},
                )
                connection.execute(
                    sa.text("""
                        UPDATE localization_request
                        SET state='FAILED',completed_at=now()
                        WHERE policy_ref=:new AND target_language=:language
                          AND state='PENDING'
                    """),
                    {"new": new_ref, "language": language},
                )
        connection.execute(
            sa.text(
                "UPDATE policy_localization SET policy_ref=:new "
                "WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        connection.execute(
            sa.text("""
                UPDATE policy_version
                SET policy_ref=:new,definition=CAST(:definition AS jsonb)
                WHERE policy_ref=:old
            """),
            {
                "old": old_ref,
                "new": new_ref,
                "definition": json.dumps(definition, ensure_ascii=False),
            },
        )

    op.create_foreign_key(
        "policy_localization_policy_ref_fkey",
        "policy_localization",
        "policy_version",
        ["policy_ref"],
        ["policy_ref"],
    )
    op.create_foreign_key(
        "policy_translation_line_policy_ref_target_language_fkey",
        "policy_translation_line",
        "policy_localization",
        ["policy_ref", "target_language"],
        ["policy_ref", "target_language"],
        ondelete="CASCADE",
    )

    sequence = int(
        connection.execute(
            sa.text("SELECT activation_sequence FROM policy_control WHERE singleton")
        ).scalar_one()
    )
    active = connection.execute(
        sa.text("SELECT * FROM policy_version WHERE state='ACTIVE'")
    ).mappings().one_or_none()
    if active is not None:
        publication_id, raw = _publication(dict(active), sequence)
        connection.execute(
            sa.text("""
                INSERT INTO outbox_event(
                    event_id,event_type,topic,partition_key,payload_digest,payload
                ) VALUES(
                    :id,'PolicyPublishedV3','policy.published.v3',:key,:digest,:payload
                ) ON CONFLICT(event_id) DO NOTHING
            """),
            {
                "id": publication_id,
                "key": active["policy_ref"],
                "digest": _digest(raw),
                "payload": raw,
            },
        )


def downgrade() -> None:
    raise RuntimeError(
        "PMS_TOPIC_DECLARATION_MIGRATION_REQUIRES_BACKUP_RESTORE_FOR_ROLLBACK"
    )
