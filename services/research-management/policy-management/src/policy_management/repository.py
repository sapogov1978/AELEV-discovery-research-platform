"""Transactional policy, localization, inbox, and outbox persistence."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, RowMapping

from policy_management.contracts import (
    LEGACY_LOCALIZATION_REQUEST_TOPIC,
    LEGACY_LOCALIZATION_RESULT_TOPIC,
    LEGACY_POLICY_PUBLISHED_TOPIC,
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_RESULT_TOPIC,
    POLICY_PUBLISHED_TOPIC,
    TRANSLATION_PRIORITY_TOPIC,
    deterministic_id,
    event,
)
from policy_management.domain import (
    LegacyPolicyDraftV3,
    PolicyDefinition,
    PolicyDraft,
    parse_stored_definition,
    sha256,
)
from policy_management.schema_release import SCHEMA_HEAD


class ConflictError(RuntimeError):
    """Raised when an idempotency or state precondition conflicts."""


class Repository:
    """Own all canonical PMS state behind one PostgreSQL transaction boundary."""

    def __init__(
        self,
        database_url: str | URL,
        *,
        max_event_bytes: int = 1_048_576,
        unsupported_language_recheck_seconds: int = 86_400,
    ) -> None:
        if not 1024 <= max_event_bytes <= 8_388_608:
            raise ValueError("PMS_EVENT_SIZE_LIMIT_INVALID")
        self.engine = create_engine(database_url, pool_pre_ping=True)
        self.max_event_bytes = max_event_bytes
        if unsupported_language_recheck_seconds < 1:
            raise ValueError("PMS_LANGUAGE_RECHECK_INTERVAL_INVALID")
        self.unsupported_language_recheck_seconds = unsupported_language_recheck_seconds

    def ready(self) -> None:
        """Check schema head and database connectivity."""
        with self.engine.connect() as connection:
            head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        if head != SCHEMA_HEAD:
            raise RuntimeError("PMS_SCHEMA_HEAD_MISMATCH")

    def create_policy(
        self, draft: PolicyDraft | LegacyPolicyDraftV3, *, actor: str
    ) -> dict[str, object]:
        """Create a new immutable draft version."""
        definition = draft.definition
        policy_ref = sha256(definition.canonical_bytes())
        policy_id = str(uuid.uuid4())
        payload = json.dumps(definition.model_dump(), ensure_ascii=False)
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT activation_sequence FROM policy_control FOR UPDATE")
            ).scalar_one()
            existing = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE policy_ref=:policy_ref"),
                    {"policy_ref": policy_ref},
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                return self._policy(existing)
            version = int(
                connection.execute(
                    text("SELECT COALESCE(MAX(version),0)+1 FROM policy_version")
                ).scalar_one()
            )
            row = (
                connection.execute(
                    text("""
                    INSERT INTO policy_version(
                        policy_id,version,state,policy_ref,definition,created_by
                    ) VALUES(
                        :policy_id,:version,'DRAFT',:policy_ref,
                        CAST(:definition AS jsonb),:actor
                    ) RETURNING *
                """),
                    {
                        "policy_id": policy_id,
                        "version": version,
                        "policy_ref": policy_ref,
                        "definition": payload,
                        "actor": actor,
                    },
                )
                .mappings()
                .one()
            )
        return self._policy(row)

    def policies(self) -> list[dict[str, object]]:
        """List versions for operators without exposing them to service contracts."""
        statement = "SELECT * FROM policy_version"
        statement += " ORDER BY version DESC"
        with self.engine.connect() as connection:
            rows = connection.execute(text(statement)).mappings().all()
        return [self._policy(row) for row in rows]

    def policy(self, version: int) -> dict[str, object]:
        """Read one exact preserved policy version."""
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE version=:version"),
                    {"version": version},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise KeyError(version)
        return self._policy(row)

    def replace_policy(
        self,
        version: int,
        definition: PolicyDefinition,
        *,
        actor: str,
    ) -> dict[str, object]:
        """Supersede a draft by appending its immutable replacement."""
        now = datetime.now(UTC)
        with self.engine.begin() as connection:
            target = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE version=:version"),
                    {"version": version},
                )
                .mappings()
                .one_or_none()
            )
            if target is None:
                raise KeyError(version)
            policy_id = str(target["policy_id"])
            connection.execute(
                text("SELECT activation_sequence FROM policy_control FOR UPDATE")
            ).scalar_one()
            target = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE policy_id=:id FOR UPDATE"),
                    {"id": policy_id},
                )
                .mappings()
                .one()
            )
            policy_ref = sha256(definition.canonical_bytes())
            if target["state"] == "SUPERSEDED" and target["superseded_by"]:
                successor = (
                    connection.execute(
                        text("SELECT * FROM policy_version WHERE policy_id=:id"),
                        {"id": target["superseded_by"]},
                    )
                    .mappings()
                    .one()
                )
                if successor["policy_ref"] == policy_ref:
                    return self._policy(successor)
            if target["state"] != "DRAFT":
                raise ConflictError("ONLY_DRAFT_POLICY_CAN_BE_REPLACED")
            if target["policy_ref"] == policy_ref:
                return self._policy(target)
            existing = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE policy_ref=:ref"),
                    {"ref": policy_ref},
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                raise ConflictError("POLICY_CONTENT_ALREADY_EXISTS")
            successor_id = str(uuid.uuid4())
            version = int(
                connection.execute(
                    text("SELECT COALESCE(MAX(version),0)+1 FROM policy_version")
                ).scalar_one()
            )
            successor = (
                connection.execute(
                    text("""
                        INSERT INTO policy_version(
                            policy_id,version,state,policy_ref,definition,
                            created_by
                        ) VALUES(
                            :id,:version,'DRAFT',:ref,CAST(:definition AS jsonb),
                            :actor
                        ) RETURNING *
                    """),
                    {
                        "id": successor_id,
                        "version": version,
                        "ref": policy_ref,
                        "definition": json.dumps(
                            definition.model_dump(), ensure_ascii=False
                        ),
                        "actor": actor,
                    },
                )
                .mappings()
                .one()
            )
            connection.execute(
                text("""
                    UPDATE policy_version
                    SET state='SUPERSEDED',lifecycle_actor=:actor,
                        lifecycle_at=:now,superseded_by=:successor
                    WHERE policy_id=:id
                """),
                {
                    "actor": actor,
                    "now": now,
                    "successor": successor_id,
                    "id": policy_id,
                },
            )
        return self._policy(successor)

    def withdraw_policy(self, version: int, *, actor: str) -> dict[str, object]:
        """Logically remove only a draft and retain its complete audit record."""
        with self.engine.begin() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT * FROM policy_version WHERE version=:version FOR UPDATE"
                    ),
                    {"version": version},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(version)
            policy_id = str(row["policy_id"])
            if row["state"] == "WITHDRAWN":
                return self._policy(row)
            if row["state"] != "DRAFT":
                raise ConflictError("ONLY_DRAFT_POLICY_CAN_BE_WITHDRAWN")
            withdrawn = (
                connection.execute(
                    text("""
                        UPDATE policy_version
                        SET state='WITHDRAWN',lifecycle_actor=:actor,lifecycle_at=:now
                        WHERE policy_id=:id
                        RETURNING *
                    """),
                    {"actor": actor, "now": datetime.now(UTC), "id": policy_id},
                )
                .mappings()
                .one()
            )
        return self._policy(withdrawn)

    def activate(self, version: int, *, actor: str) -> dict[str, object]:
        """Atomically switch the single policy and publish its immutable snapshot."""
        now = datetime.now(UTC)
        with self.engine.begin() as connection:
            row = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE version=:version"),
                    {"version": version},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(version)
            policy_id = str(row["policy_id"])
            connection.execute(
                text("SELECT activation_sequence FROM policy_control FOR UPDATE")
            ).scalar_one()
            row = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE policy_id=:id FOR UPDATE"),
                    {"id": policy_id},
                )
                .mappings()
                .one()
            )
            if row["state"] == "ACTIVE":
                return self._policy(row)
            if row["state"] not in {"DRAFT", "RETIRED"}:
                raise ConflictError("POLICY_VERSION_NOT_ACTIVATABLE")
            connection.execute(
                text("UPDATE policy_version SET state='RETIRED' WHERE state='ACTIVE'")
            )
            activated = (
                connection.execute(
                    text("""
                    UPDATE policy_version
                    SET state='ACTIVE',activated_by=:actor,activated_at=:now
                    WHERE policy_id=:id
                    RETURNING *
                """),
                    {"id": policy_id, "actor": actor, "now": now},
                )
                .mappings()
                .one()
            )
            connection.execute(
                text("""
                    UPDATE policy_control
                    SET activation_sequence=activation_sequence+1
                """)
            )
            sequence = int(
                connection.execute(
                    text("SELECT activation_sequence FROM policy_control")
                ).scalar_one()
            )
            definition = parse_stored_definition(activated["definition"])
            contract_major = definition.contract_major
            event_name = f"PolicyPublishedV{contract_major}"
            published_topic = (
                POLICY_PUBLISHED_TOPIC
                if contract_major == 4
                else LEGACY_POLICY_PUBLISHED_TOPIC
            )
            publication_id = deterministic_id(
                f"policy-publication-v{contract_major}",
                activated["policy_ref"],
                sequence,
            )
            raw, digest = event(
                event_name,
                event_id=publication_id,
                subject="policy/" + str(activated["policy_ref"]),
                correlation_id=publication_id,
                causation_id=publication_id,
                data={
                    "recorded_at": now.isoformat(),
                    "publication_id": publication_id,
                    "policy_ref": str(activated["policy_ref"]),
                    "source_language": definition.source_language,
                    "title": definition.title,
                    "description": definition.description,
                    "positive_terms": definition.positive_terms,
                    "negative_terms": definition.negative_terms,
                    **(
                        {"target_actions": definition.target_actions}
                        if isinstance(definition, PolicyDefinition)
                        else {}
                    ),
                    "activated_at": now.isoformat(),
                },
            )
            self._outbox(
                connection,
                publication_id,
                event_name,
                published_topic,
                str(activated["policy_ref"]),
                raw,
                digest,
            )
        return self._policy(activated)

    def request_localization(
        self,
        *,
        request_id: str,
        request_digest: str,
        target_language: str,
        requested_by: str,
        causation_id: str,
        contract_major: int | None = None,
    ) -> dict[str, object]:
        """Resolve the active policy and enqueue every missing line at priority."""
        with self.engine.begin() as connection:
            previous = (
                connection.execute(
                    text(
                        "SELECT * FROM localization_request "
                        "WHERE request_id=:request_id"
                    ),
                    {"request_id": request_id},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise ConflictError("LOCALIZATION_REQUEST_CONFLICT")
                return self._localization_request(previous)
            connection.execute(
                text("SELECT activation_sequence FROM policy_control FOR UPDATE")
            ).scalar_one()
            policy = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE state='ACTIVE'")
                )
                .mappings()
                .one_or_none()
            )
            if policy is None:
                raise KeyError("active-policy")
            definition = parse_stored_definition(policy["definition"])
            selected_major = definition.contract_major
            if contract_major is not None and contract_major != selected_major:
                raise ConflictError("POLICY_CONTRACT_MAJOR_MISMATCH")
            policy_ref = str(policy["policy_ref"])
            connection.execute(
                text("""
                    INSERT INTO localization_request(
                        request_id,request_digest,policy_ref,target_language,
                        requested_by,state,contract_major
                    ) VALUES(
                        :request_id,:request_digest,:policy_ref,
                        :target_language,:requested_by,'PENDING',:contract_major
                    )
                """),
                {
                    "request_id": request_id,
                    "request_digest": request_digest,
                    "policy_ref": policy_ref,
                    "target_language": target_language,
                    "requested_by": requested_by,
                    "contract_major": selected_major,
                },
            )
            localization = (
                connection.execute(
                    text("""
                    SELECT * FROM policy_localization
                    WHERE policy_ref=:policy_ref AND target_language=:language
                    FOR UPDATE
                """),
                    {"policy_ref": policy_ref, "language": target_language},
                )
                .mappings()
                .one_or_none()
            )
            if localization is None:
                connection.execute(
                    text("""
                        INSERT INTO policy_localization(
                            policy_ref,target_language,state
                        ) VALUES(:policy_ref,:language,'PENDING')
                    """),
                    {
                        "policy_ref": policy_ref,
                        "language": target_language,
                    },
                )
                if target_language == definition.source_language:
                    localization_ref = self._localization_ref(
                        policy_ref, target_language, definition.lines
                    )
                    connection.execute(
                        text("""
                            UPDATE policy_localization
                            SET state='READY',translated_lines=CAST(:lines AS jsonb),
                                localization_ref=:localization_ref,updated_at=now()
                            WHERE policy_ref=:policy_ref AND target_language=:language
                        """),
                        {
                            "policy_ref": policy_ref,
                            "language": target_language,
                            "lines": json.dumps(definition.lines, ensure_ascii=False),
                            "localization_ref": localization_ref,
                        },
                    )
                else:
                    self._enqueue_lines(
                        connection,
                        policy_ref=policy_ref,
                        source_language=definition.source_language,
                        target_language=target_language,
                        lines=definition.lines,
                        causation_id=causation_id,
                        attempt=1,
                    )
            current = (
                connection.execute(
                    text("""
                    SELECT * FROM policy_localization
                    WHERE policy_ref=:policy_ref AND target_language=:language
                """),
                    {"policy_ref": policy_ref, "language": target_language},
                )
                .mappings()
                .one()
            )
            if current["state"] in {"READY", "FAILED"}:
                self._complete_waiters(connection, policy, current, causation_id)
            result = (
                connection.execute(
                    text(
                        "SELECT * FROM localization_request "
                        "WHERE request_id=:request_id"
                    ),
                    {"request_id": request_id},
                )
                .mappings()
                .one()
            )
        return self._localization_request(result)

    def localizations(self) -> list[dict[str, object]]:
        """List canonical localized policies and progress."""
        query = """
            SELECT p.version,p.state AS policy_state,p.policy_ref,
                   l.target_language,l.state,l.translated_lines,l.localization_ref,
                   l.error_code,l.created_at,l.updated_at,l.current_attempt,
                   CASE WHEN l.state='FAILED' AND l.error_code IN (
                       'TRANSLATOR_UNSUPPORTED_TARGET_LANGUAGE',
                       'TRANSLATOR_UNSUPPORTED_SOURCE_LANGUAGE'
                   ) THEN true ELSE false END AS uses_english_fallback,
                   'en' AS fallback_language,
                   count(t.request_id) AS total_lines,
                   count(t.request_id) FILTER (WHERE t.state='READY') AS completed_lines
            FROM policy_localization l
            JOIN policy_version p ON p.policy_ref=l.policy_ref
            LEFT JOIN policy_translation_line t
              ON t.policy_ref=l.policy_ref AND t.target_language=l.target_language
             AND t.attempt=l.current_attempt
        """
        query += """
            GROUP BY p.version,p.state,p.policy_ref,
                     l.policy_ref,l.target_language
            ORDER BY p.version DESC,l.target_language
        """
        with self.engine.connect() as connection:
            rows = connection.execute(text(query)).mappings().all()
        return [dict(row) for row in rows]

    def retry_localization(
        self,
        *,
        target_language: str,
        actor: str,
        causation_id: str,
    ) -> dict[str, object]:
        """Start a new preserved attempt for the active policy localization."""
        with self.engine.begin() as connection:
            policy = (
                connection.execute(
                    text("SELECT * FROM policy_version WHERE state='ACTIVE'")
                )
                .mappings()
                .one_or_none()
            )
            if policy is None:
                raise KeyError("active-policy")
            definition = parse_stored_definition(policy["definition"])
            if target_language == definition.source_language:
                raise ConflictError("SOURCE_LANGUAGE_DOES_NOT_REQUIRE_TRANSLATION")
            localization = (
                connection.execute(
                    text("""
                        SELECT * FROM policy_localization
                        WHERE policy_ref=:policy_ref AND target_language=:language
                        FOR UPDATE
                    """),
                    {
                        "policy_ref": policy["policy_ref"],
                        "language": target_language,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if localization is None:
                raise KeyError(target_language)
            attempt = int(localization["current_attempt"]) + 1
            connection.execute(
                text("""
                    UPDATE policy_translation_line SET state='SUPERSEDED'
                    WHERE policy_ref=:policy_ref AND target_language=:language
                      AND attempt=:previous_attempt AND state='PENDING'
                """),
                {
                    "policy_ref": policy["policy_ref"],
                    "language": target_language,
                    "previous_attempt": localization["current_attempt"],
                },
            )
            connection.execute(
                text("""
                    UPDATE policy_localization
                    SET state='PENDING',translated_lines=NULL,localization_ref=NULL,
                        error_code=NULL,current_attempt=:attempt,
                        updated_at=now()
                    WHERE policy_ref=:policy_ref AND target_language=:language
                """),
                {
                    "policy_ref": policy["policy_ref"],
                    "language": target_language,
                    "attempt": attempt,
                },
            )
            self._enqueue_lines(
                connection,
                policy_ref=str(policy["policy_ref"]),
                source_language=definition.source_language,
                target_language=target_language,
                lines=definition.lines,
                causation_id=causation_id,
                attempt=attempt,
            )
        return {
            "policy_ref": str(policy["policy_ref"]),
            "target_language": target_language,
            "state": "PENDING",
            "attempt": attempt,
            "requested_by": actor,
        }

    def retry_outdated_unsupported_localizations(self, limit: int = 100) -> int:
        """Recheck unsupported languages daily without knowing provider changes."""
        with self.engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                    SELECT l.target_language,l.current_attempt
                    FROM policy_localization l
                    JOIN policy_version p ON p.policy_ref=l.policy_ref
                    WHERE p.state='ACTIVE' AND l.state='FAILED'
                      AND l.error_code IN (
                        'TRANSLATOR_UNSUPPORTED_TARGET_LANGUAGE',
                        'TRANSLATOR_UNSUPPORTED_SOURCE_LANGUAGE'
                      )
                      AND l.updated_at < now()-make_interval(secs => :seconds)
                    ORDER BY l.updated_at
                    LIMIT :limit
                """),
                    {
                        "limit": limit,
                        "seconds": self.unsupported_language_recheck_seconds,
                    },
                )
                .mappings()
                .all()
            )
        retried = 0
        for row in rows:
            identity = deterministic_id(
                "pms-scheduled-localization-retry",
                row["target_language"],
                row["current_attempt"],
            )
            try:
                self.retry_localization(
                    target_language=str(row["target_language"]),
                    actor="scheduler:language-recheck",
                    causation_id=identity,
                )
            except (ConflictError, KeyError):
                continue
            retried += 1
        return retried

    def import_localization(
        self, *, policy_ref: str, target_language: str, lines: list[str]
    ) -> dict[str, object]:
        """Import one verified legacy localization before consumers switch."""
        with self.engine.begin() as connection:
            policy = connection.execute(
                text("SELECT definition FROM policy_version WHERE policy_ref=:ref"),
                {"ref": policy_ref},
            ).scalar_one_or_none()
            if policy is None:
                raise KeyError(policy_ref)
            definition = parse_stored_definition(policy)
            if len(lines) != len(definition.lines) or any(not line for line in lines):
                raise ConflictError("LOCALIZATION_IMPORT_CARDINALITY_MISMATCH")
            localization_ref = self._localization_ref(
                policy_ref, target_language, lines
            )
            existing = (
                connection.execute(
                    text("""
                    SELECT state,translated_lines,localization_ref
                    FROM policy_localization
                    WHERE policy_ref=:ref AND target_language=:language
                    FOR UPDATE
                """),
                    {"ref": policy_ref, "language": target_language},
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None and (
                existing["state"] != "READY"
                or existing["translated_lines"] != lines
                or existing["localization_ref"] != localization_ref
            ):
                raise ConflictError("LOCALIZATION_IMPORT_CONFLICT")
            connection.execute(
                text("""
                    INSERT INTO policy_localization(
                        policy_ref,target_language,state,translated_lines,
                        localization_ref,error_code
                    ) VALUES(
                        :ref,:language,'READY',CAST(:lines AS jsonb),
                        :localization_ref,NULL
                    ) ON CONFLICT(policy_ref,target_language) DO NOTHING
                """),
                {
                    "ref": policy_ref,
                    "language": target_language,
                    "lines": json.dumps(lines, ensure_ascii=False),
                    "localization_ref": localization_ref,
                },
            )
        return {
            "policy_ref": policy_ref,
            "target_language": target_language,
            "state": "READY",
            "localization_ref": localization_ref,
        }

    def accept_localization_request(
        self, raw: bytes, *, topic: str, partition: int, offset: int
    ) -> dict[str, object]:
        """Persist an external command before creating translation work."""
        payload = cast(dict[str, Any], json.loads(raw))
        data = cast(dict[str, Any], payload["data"])
        contract_major = int(str(data["schema_version"]).split(".", 1)[0])
        expected_topic = (
            LOCALIZATION_REQUEST_TOPIC
            if contract_major == 4
            else LEGACY_LOCALIZATION_REQUEST_TOPIC
        )
        if contract_major not in {3, 4} or topic != expected_topic:
            raise ConflictError("POLICY_LOCALIZATION_REQUEST_TOPIC_INVALID")
        digest = sha256(raw)
        result = self.request_localization(
            request_id=str(data["request_id"]),
            request_digest=digest,
            target_language=str(data["target_language"]),
            requested_by=str(data["requested_by"]),
            causation_id=str(payload["id"]),
            contract_major=contract_major,
        )
        # The request transaction is idempotent. Persisting it before this inbox
        # marker makes a crash replay safe instead of acknowledging lost work.
        with self.engine.begin() as connection:
            self._inbox(
                connection,
                source=str(payload["source"]),
                event_id=str(payload["id"]),
                digest=digest,
                raw=raw,
                topic=topic,
                partition=partition,
                offset=offset,
            )
        return result

    def accept_translation_result(
        self, raw: bytes, *, topic: str, partition: int, offset: int
    ) -> None:
        """Save one translator result and atomically release a complete policy."""
        payload = cast(dict[str, Any], json.loads(raw))
        data = cast(dict[str, Any], payload["data"])
        with self.engine.begin() as connection:
            line = (
                connection.execute(
                    text(
                        "SELECT * FROM policy_translation_line "
                        "WHERE request_id=:request_id FOR UPDATE"
                    ),
                    {"request_id": data["request_id"]},
                )
                .mappings()
                .one_or_none()
            )
            if line is None:
                return
            if not self._inbox(
                connection,
                source=str(payload["source"]),
                event_id=str(payload["id"]),
                digest=sha256(raw),
                raw=raw,
                topic=topic,
                partition=partition,
                offset=offset,
            ):
                return
            if line["state"] == "SUPERSEDED":
                return
            if line["state"] != "PENDING":
                raise ConflictError("TRANSLATION_RESULT_ALREADY_FINAL")
            request_digest = connection.execute(
                text(
                    "SELECT payload_digest FROM outbox_event WHERE event_id=:request_id"
                ),
                {"request_id": data["request_id"]},
            ).scalar_one()
            if data["request_digest"] != request_digest:
                raise ConflictError("TRANSLATION_RESULT_DIGEST_MISMATCH")
            if data["source_digest"] != line["source_digest"]:
                raise ConflictError("TRANSLATION_RESULT_SOURCE_MISMATCH")
            policy = connection.execute(
                text(
                    "SELECT definition FROM policy_version WHERE policy_ref=:policy_ref"
                ),
                {"policy_ref": line["policy_ref"]},
            ).scalar_one()
            definition = parse_stored_definition(policy)
            if data["source_language"] != definition.source_language:
                raise ConflictError("TRANSLATION_RESULT_SOURCE_LANGUAGE_MISMATCH")
            if data["target_language"] != line["target_language"]:
                raise ConflictError("TRANSLATION_RESULT_TARGET_LANGUAGE_MISMATCH")
            current_attempt = connection.execute(
                text("""
                    SELECT current_attempt FROM policy_localization
                    WHERE policy_ref=:policy_ref AND target_language=:language
                """),
                {
                    "policy_ref": line["policy_ref"],
                    "language": line["target_language"],
                },
            ).scalar_one()
            if int(line["attempt"]) != int(current_attempt):
                connection.execute(
                    text(
                        "UPDATE policy_translation_line SET state='SUPERSEDED' "
                        "WHERE request_id=:request_id"
                    ),
                    {"request_id": data["request_id"]},
                )
                return
            if data["status"] == "FAILED":
                connection.execute(
                    text("""
                        UPDATE policy_translation_line
                        SET state='FAILED',error_code=:error,
                            execution_duration_ms=:duration
                        WHERE request_id=:request_id
                    """),
                    {
                        "request_id": data["request_id"],
                        "error": str(data["error_code"])[:128],
                        "duration": data.get("execution_duration_ms"),
                    },
                )
                connection.execute(
                    text("""
                        UPDATE policy_localization
                        SET state='FAILED',error_code=:error,updated_at=now()
                        WHERE policy_ref=:policy_ref AND target_language=:language
                    """),
                    {
                        "policy_ref": line["policy_ref"],
                        "language": line["target_language"],
                        "error": str(data["error_code"])[:128],
                    },
                )
            else:
                connection.execute(
                    text("""
                        UPDATE policy_translation_line
                        SET state='READY',translated_text=:translated,error_code=NULL,
                            execution_duration_ms=:duration
                        WHERE request_id=:request_id
                    """),
                    {
                        "request_id": data["request_id"],
                        "translated": data["translated_text"],
                        "duration": data.get("execution_duration_ms"),
                    },
                )
                unfinished = int(
                    connection.execute(
                        text("""
                            SELECT count(*) FROM policy_translation_line
                            WHERE policy_ref=:policy_ref AND target_language=:language
                              AND attempt=:attempt AND state<>'READY'
                        """),
                        {
                            "policy_ref": line["policy_ref"],
                            "language": line["target_language"],
                            "attempt": line["attempt"],
                        },
                    ).scalar_one()
                )
                if unfinished == 0:
                    translated = list(
                        connection.execute(
                            text("""
                                SELECT translated_text FROM policy_translation_line
                                WHERE policy_ref=:policy_ref
                                  AND target_language=:language
                                  AND attempt=:attempt
                                ORDER BY line_index
                            """),
                            {
                                "policy_ref": line["policy_ref"],
                                "language": line["target_language"],
                                "attempt": line["attempt"],
                            },
                        ).scalars()
                    )
                    localization_ref = self._localization_ref(
                        str(line["policy_ref"]),
                        str(line["target_language"]),
                        cast(list[str], translated),
                    )
                    connection.execute(
                        text("""
                            UPDATE policy_localization
                            SET state='READY',translated_lines=CAST(:lines AS jsonb),
                                localization_ref=:ref,error_code=NULL,updated_at=now()
                            WHERE policy_ref=:policy_ref AND target_language=:language
                        """),
                        {
                            "policy_ref": line["policy_ref"],
                            "language": line["target_language"],
                            "lines": json.dumps(translated, ensure_ascii=False),
                            "ref": localization_ref,
                        },
                    )
            localization = (
                connection.execute(
                    text("""
                    SELECT * FROM policy_localization
                    WHERE policy_ref=:policy_ref AND target_language=:language
                """),
                    {
                        "policy_ref": line["policy_ref"],
                        "language": line["target_language"],
                    },
                )
                .mappings()
                .one()
            )
            if localization["state"] in {"READY", "FAILED"}:
                policy = (
                    connection.execute(
                        text(
                            "SELECT * FROM policy_version WHERE policy_ref=:policy_ref"
                        ),
                        {"policy_ref": line["policy_ref"]},
                    )
                    .mappings()
                    .one()
                )
                self._complete_waiters(
                    connection, policy, localization, str(payload["id"])
                )

    def pending_outbox(self, limit: int = 100) -> list[dict[str, object]]:
        """Read a stable bounded publication batch."""
        with self.engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                    SELECT event_id,topic,partition_key,payload,payload_digest
                    FROM outbox_event WHERE state='PENDING'
                    ORDER BY created_at,event_id LIMIT :limit
                """),
                    {"limit": limit},
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    def mark_published(self, event_id: str, digest: str) -> None:
        """Advance only the exact bytes acknowledged by Kafka."""
        with self.engine.begin() as connection:
            changed = connection.execute(
                text("""
                    UPDATE outbox_event SET state='PUBLISHED',published_at=now()
                    WHERE event_id=:id AND payload_digest=:digest AND state='PENDING'
                """),
                {"id": event_id, "digest": digest},
            ).rowcount
        if changed not in {0, 1}:
            raise RuntimeError("PMS_OUTBOX_STATE_INVALID")

    def metrics(self) -> dict[str, int | float]:
        """Return bounded aggregate operational counters."""
        with self.engine.connect() as connection:
            localization_rows = connection.execute(
                text("SELECT state,count(*) FROM policy_localization GROUP BY state")
            ).all()
            policy_rows = connection.execute(
                text("SELECT state,count(*) FROM policy_version GROUP BY state")
            ).all()
            line_rows = connection.execute(
                text(
                    "SELECT state,count(*) FROM policy_translation_line GROUP BY state"
                )
            ).all()
            pending = int(
                connection.execute(
                    text("SELECT count(*) FROM outbox_event WHERE state='PENDING'")
                ).scalar_one()
            )
            oldest = int(
                connection.execute(
                    text("""
                        SELECT COALESCE(
                            EXTRACT(EPOCH FROM now()-min(created_at)),0
                        )::bigint
                        FROM outbox_event WHERE state='PENDING'
                    """)
                ).scalar_one()
            )
            translation_pending = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM policy_translation_line "
                        "WHERE state='PENDING'"
                    )
                ).scalar_one()
            )
            request_pending = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM localization_request "
                        "WHERE state='PENDING'"
                    )
                ).scalar_one()
            )
            retry_total = int(
                connection.execute(
                    text(
                        "SELECT COALESCE(sum(current_attempt-1),0) "
                        "FROM policy_localization"
                    )
                ).scalar_one()
            )
            failed_lines = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM policy_translation_line "
                        "WHERE state='FAILED'"
                    )
                ).scalar_one()
            )
            duration = connection.execute(
                text("""
                    SELECT count(*),COALESCE(sum(seconds),0),COALESCE(max(seconds),0)
                    FROM (
                        SELECT sum(t.execution_duration_ms)/1000.0 AS seconds
                        FROM policy_localization l
                        JOIN policy_translation_line t
                          ON t.policy_ref=l.policy_ref
                         AND t.target_language=l.target_language
                         AND t.attempt=l.current_attempt
                        WHERE l.state='READY'
                        GROUP BY l.policy_ref,l.target_language,l.current_attempt,
                                 l.translated_lines
                        HAVING count(t.request_id)=
                               jsonb_array_length(l.translated_lines)
                           AND count(t.execution_duration_ms)=count(*)
                           AND bool_and(t.state='READY')
                    ) measured
                """)
            ).one()
            pending_age = float(
                connection.execute(
                    text("""
                        SELECT COALESCE(
                            EXTRACT(EPOCH FROM now()-min(o.created_at)),0
                        )
                        FROM policy_localization l
                        JOIN policy_translation_line t
                          ON t.policy_ref=l.policy_ref
                         AND t.target_language=l.target_language
                         AND t.attempt=l.current_attempt
                        JOIN outbox_event o ON o.event_id=t.request_id
                        WHERE l.state='PENDING'
                    """)
                ).scalar_one()
            )
        values: dict[str, int | float] = {
            "LOCALIZATION_" + str(state): int(total)
            for state, total in localization_rows
        }
        values.update(
            {"POLICY_" + str(state): int(total) for state, total in policy_rows}
        )
        values.update({"LINE_" + str(state): int(total) for state, total in line_rows})
        values["OUTBOX_PENDING"] = pending
        values["OUTBOX_OLDEST_AGE_SECONDS"] = oldest
        values["TRANSLATION_LINES_PENDING"] = translation_pending
        values["LOCALIZATION_REQUESTS_PENDING"] = request_pending
        values["LOCALIZATION_RETRIES_TOTAL"] = retry_total
        values["TRANSLATION_LINE_FAILURES_TOTAL"] = failed_lines
        values["TRANSLATION_EXECUTION_COUNT"] = int(duration[0])
        values["TRANSLATION_EXECUTION_SUM_SECONDS"] = float(duration[1])
        values["TRANSLATION_EXECUTION_MAX_SECONDS"] = float(duration[2])
        values["LOCALIZATION_PENDING_AGE_SECONDS"] = pending_age
        return values

    def _enqueue_lines(
        self,
        connection: Any,
        *,
        policy_ref: str,
        source_language: str,
        target_language: str,
        lines: list[str],
        causation_id: str,
        attempt: int,
    ) -> None:
        for index, line in enumerate(lines):
            source_digest = sha256(line.encode())
            request_id = deterministic_id(
                "pms-translation",
                policy_ref,
                target_language,
                index,
                attempt,
                source_digest,
            )
            raw, digest = event(
                "TranslationRequestedV2",
                event_id=request_id,
                subject="translation/" + request_id,
                correlation_id=request_id,
                causation_id=causation_id,
                owner_context="TECHNICAL_CLIENT",
                data={
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "request_id": request_id,
                    "source_language": source_language,
                    "target_language": target_language,
                    "source_digest": source_digest,
                    "text": line,
                },
            )
            connection.execute(
                text("""
                    INSERT INTO policy_translation_line(
                        request_id,policy_ref,target_language,line_index,
                        source_digest,state,attempt
                    ) VALUES(
                        :request_id,:policy_ref,:language,:line_index,:digest,'PENDING',
                        :attempt
                    )
                    ON CONFLICT(request_id) DO NOTHING
                """),
                {
                    "request_id": request_id,
                    "policy_ref": policy_ref,
                    "language": target_language,
                    "line_index": index,
                    "digest": source_digest,
                    "attempt": attempt,
                },
            )
            self._outbox(
                connection,
                request_id,
                "TranslationRequestedV2",
                TRANSLATION_PRIORITY_TOPIC,
                request_id,
                raw,
                digest,
            )

    def _complete_waiters(
        self,
        connection: Any,
        policy: RowMapping,
        localization: RowMapping,
        causation_id: str,
    ) -> None:
        definition = parse_stored_definition(policy["definition"])
        waiting = (
            connection.execute(
                text("""
                SELECT * FROM localization_request
                WHERE policy_ref=:policy_ref AND target_language=:language
                  AND state='PENDING'
                FOR UPDATE
            """),
                {
                    "policy_ref": policy["policy_ref"],
                    "language": localization["target_language"],
                },
            )
            .mappings()
            .all()
        )
        state = str(localization["state"])
        lines = (
            cast(list[str], localization["translated_lines"])
            if state == "READY"
            else []
        )
        localization_ref = str(
            localization["localization_ref"]
            or self._localization_ref(
                str(policy["policy_ref"]), str(localization["target_language"]), []
            )
        )
        for request in waiting:
            contract_major = int(request["contract_major"])
            event_name = f"PolicyLocalizationProvidedV{contract_major}"
            result_topic = (
                LOCALIZATION_RESULT_TOPIC
                if contract_major == 4
                else LEGACY_LOCALIZATION_RESULT_TOPIC
            )
            response_id = deterministic_id(
                f"pms-localization-result-v{contract_major}",
                request["request_id"],
                policy["policy_ref"],
            )
            raw, digest = event(
                event_name,
                event_id=response_id,
                subject="policy/" + str(policy["policy_ref"]),
                correlation_id=str(request["request_id"]),
                causation_id=causation_id,
                data={
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "request_id": str(request["request_id"]),
                    "policy_ref": str(policy["policy_ref"]),
                    "source_language": definition.source_language,
                    "target_language": str(localization["target_language"]),
                    "status": state,
                    **(
                        definition.localized(lines)
                        if state == "READY"
                        else {
                            "title": "",
                            "description": "",
                            "positive_terms": [],
                            "negative_terms": [],
                            **({"target_actions": []} if contract_major == 4 else {}),
                        }
                    ),
                    "localization_ref": localization_ref,
                    "error_code": str(localization["error_code"] or ""),
                },
            )
            self._outbox(
                connection,
                response_id,
                event_name,
                result_topic,
                str(request["request_id"]),
                raw,
                digest,
            )
            connection.execute(
                text("""
                    UPDATE localization_request
                    SET state=:state,completed_at=now()
                    WHERE request_id=:request_id
                """),
                {"state": state, "request_id": request["request_id"]},
            )

    def _outbox(
        self,
        connection: Any,
        event_id: str,
        event_type: str,
        topic: str,
        key: str,
        raw: bytes,
        digest: str,
    ) -> None:
        if len(raw) > self.max_event_bytes:
            raise ConflictError("PMS_EVENT_TOO_LARGE")
        existing = connection.execute(
            text("SELECT payload_digest FROM outbox_event WHERE event_id=:id"),
            {"id": event_id},
        ).scalar_one_or_none()
        if existing is not None and existing != digest:
            raise ConflictError("PMS_OUTBOX_EVENT_CONFLICT")
        connection.execute(
            text("""
                INSERT INTO outbox_event(
                    event_id,event_type,topic,partition_key,payload_digest,payload
                ) VALUES(:id,:event_type,:topic,:key,:digest,:payload)
                ON CONFLICT(event_id) DO NOTHING
            """),
            {
                "id": event_id,
                "event_type": event_type,
                "topic": topic,
                "key": key,
                "digest": digest,
                "payload": raw,
            },
        )

    @staticmethod
    def _inbox(
        connection: Any,
        *,
        source: str,
        event_id: str,
        digest: str,
        raw: bytes,
        topic: str,
        partition: int,
        offset: int,
    ) -> bool:
        previous = connection.execute(
            text("""
                SELECT payload_digest FROM inbox_event
                WHERE event_source=:source AND event_id=:event_id
            """),
            {"source": source, "event_id": event_id},
        ).scalar_one_or_none()
        if previous is not None:
            if previous != digest:
                raise ConflictError("PMS_INBOX_EVENT_CONFLICT")
            return False
        connection.execute(
            text("""
                INSERT INTO inbox_event(
                    event_source,event_id,payload_digest,payload,topic,
                    kafka_partition,kafka_offset
                ) VALUES(
                    :source,:event_id,:digest,:payload,:topic,:partition,:offset
                )
            """),
            {
                "source": source,
                "event_id": event_id,
                "digest": digest,
                "payload": raw,
                "topic": topic,
                "partition": partition,
                "offset": offset,
            },
        )
        return True

    @staticmethod
    def _policy(row: RowMapping) -> dict[str, object]:
        return {
            "policy_id": str(row["policy_id"]),
            "version": int(row["version"]),
            "state": str(row["state"]),
            "policy_ref": str(row["policy_ref"]),
            "definition": dict(row["definition"]),
            "created_by": str(row["created_by"]),
            "created_at": row["created_at"],
            "activated_by": row["activated_by"],
            "activated_at": row["activated_at"],
            "lifecycle_actor": row["lifecycle_actor"],
            "lifecycle_at": row["lifecycle_at"],
            "superseded_by": row["superseded_by"],
        }

    @staticmethod
    def _localization_request(row: RowMapping) -> dict[str, object]:
        return {
            "request_id": str(row["request_id"]),
            "policy_ref": str(row["policy_ref"]),
            "target_language": str(row["target_language"]),
            "state": str(row["state"]),
        }

    @staticmethod
    def _localization_ref(
        policy_ref: str, target_language: str, lines: list[str]
    ) -> str:
        return sha256(
            json.dumps(
                {
                    "policy_ref": policy_ref,
                    "target_language": target_language,
                    "lines": lines,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        )
