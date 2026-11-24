from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from aelev_runtime.process_control import ProcessController
from aelev_runtime.search import search_pattern
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from base_screening.contracts import DeltaBatch, KafkaCoordinate
from base_screening.health_heartbeat import observe_engine
from base_screening.languages import canonical_language, language_context
from base_screening.observability import measured_stage
from base_screening.outbox import OutboxRecord
from base_screening.policy import (
    ExplorationPolicy,
    ExtractedFeatures,
    semantic_profile_from_definition,
    validate_policy_definition,
)
from base_screening.processes import DEPENDENCIES, ROLES, reset_unfinished
from base_screening.schema import SCHEMA_HEAD
from base_screening.skip_rechecks import (
    next_skip_recheck_stage,
    skip_recheck_seconds,
)

_LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")
_INCOMING_ROUTE_STATES = ("DISCOVERED", "RUNNING", "RETRY_SCHEDULED")
_WAITING_ROUTE_REASONS = ("POLICY_LOCALIZATION_PENDING",)

# Shared by ordinary claims and the audited initial cohort selector. Selection
# never grants processing authority: every exact-ID claim rechecks these gates.
FRONTIER_AUTHORITY = """
    AND EXISTS (SELECT 1 FROM frontier_provenance AS provenance
        WHERE provenance.frontier_id=frontier_item.frontier_id
        AND provenance.active AND provenance.origin_kind='ZONE_INGESTION_DOMAIN')
    AND EXISTS (SELECT 1 FROM domain_delegation AS delegation
        WHERE delegation.domain_name=frontier_item.domain_name AND delegation.active)
    AND (CAST(:domain_name_scope AS text) IS NULL OR domain_name=:domain_name_scope)
"""


class InputConflictError(RuntimeError):
    pass


def _string_sequence(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        return []
    return [item for item in cast(Sequence[object], value) if isinstance(item, str)]


def _semantic_evidence(features: ExtractedFeatures) -> dict[str, object]:
    document = next(
        (
            item
            for item in features.representative_documents
            if features.semantic_request is not None
            and item.get("handoff_request") == features.semantic_request
        ),
        None,
    )
    return {
        "document_url": document.get("url") if document is not None else None,
        "document_digest": document.get("text_digest")
        if document is not None
        else None,
        "status": features.semantic_status,
        "profile_ref": features.semantic_profile_ref,
        "error_code": features.semantic_error_code,
        "request": features.semantic_request,
    }


@dataclass(frozen=True, slots=True)
class FrontierLease:
    frontier_id: str
    url: str
    domain_name: str
    attempt_count: int
    depth: int = 0
    triage_reason_codes: tuple[str, ...] = ()
    section_id: str | None = None
    queue_age_ms: float = 0
    skip_recheck_stage: str | None = None


@dataclass(frozen=True, slots=True)
class TriageResult:
    state: str
    policy_version: str
    reason_codes: tuple[str, ...]
    resolved_url: str
    protocol: str
    content_type: str
    content_bytes: int
    content_digest: str
    latest_content_date: str | None
    observed_at: datetime
    extracted_features: dict[str, object]
    redirect_chain: tuple[RedirectHop, ...] = ()
    captured_snapshot: ResearchSnapshot | None = None


@dataclass(frozen=True, slots=True)
class RedirectHop:
    source_url: str
    target_url: str
    mechanism: str
    status_code: int | None


@dataclass(frozen=True, slots=True)
class ResearchSnapshot:
    snapshot_id: str
    source_url: str
    resolved_url: str
    content_type: str
    content_bytes: int
    content_digest: str
    compressed_payload: bytes
    observed_at: datetime


def _localization_source(
    policy: ExplorationPolicy,
) -> tuple[dict[str, object], str] | None:
    raw_profile = policy.definition.get("subject_profile")
    profile = semantic_profile_from_definition(policy.definition)
    if not isinstance(raw_profile, dict) or profile is None:
        return None
    return cast(dict[str, object], raw_profile), profile.reference


class Repository:
    def __init__(
        self,
        database_url: str,
        *,
        handoff_enabled: bool = False,
        concurrent_workers: int = 1,
        background_readers: int = 0,
        triage_zone_scope: str | None = None,
        policy_management_required: bool = False,
    ) -> None:
        from base_screening.parallel_workers import validate_concurrency

        validate_concurrency(concurrent_workers)
        if not 0 <= background_readers <= 2:
            raise ValueError("background reader count must be between 0 and 2")
        self.handoff_enabled = handoff_enabled
        self.triage_zone_scope = triage_zone_scope
        self.policy_management_required = policy_management_required
        self._engine: Engine = create_engine(
            database_url,
            pool_pre_ping=True,
            # Keep fewer idle sessions across many process replicas. Held
            # process barriers are checked out, not idle pool capacity.
            pool_size=concurrent_workers,
            # Capacity: one barrier and one transaction per slot, a sampler
            # and two short control operations. Keep excess connections out of
            # the idle cache so four replicas do not exhaust the shared server.
            # Preserve the total domain-worker capacity (2*slots+3); each
            # API background reader needs a lease and source transaction.
            max_overflow=concurrent_workers + 3 + 2 * background_readers,
            pool_timeout=5,
            pool_recycle=300,
            hide_parameters=True,
        )
        self.processes = ProcessController(
            self._engine,
            roles=ROLES,
            reset=reset_unfinished,
            dependencies=DEPENDENCIES,
        )
        observe_engine(self._engine)

    def close(self) -> None:
        self.processes.close()
        self._engine.dispose()

    def verify_schema(self) -> None:
        from base_screening.schema_release import describe

        describe()
        with self._engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        if version != SCHEMA_HEAD:
            raise RuntimeError(f"schema is {version}, expected {SCHEMA_HEAD}")

    @staticmethod
    def reschedule_localization_waiters(
        connection: Connection,
        *,
        policy_id: str,
        version: int,
        language: str,
        frontier_id: str | None = None,
    ) -> int:
        return int(
            connection.execute(
                text("""
                    WITH latest_decision AS (
                        SELECT DISTINCT ON (features.frontier_id)
                               features.frontier_id, decision.decision_id,
                               decision.reason_codes, features.features
                        FROM frontier_policy_decision AS decision
                        JOIN frontier_feature_set AS features
                          ON features.feature_set_id = decision.feature_set_id
                        JOIN exploration_policy AS policy
                          ON policy.policy_id = decision.policy_id
                         AND policy.version = decision.version
                         AND policy.state = 'ACTIVE'
                        WHERE decision.policy_id = :policy_id
                          AND decision.version = :version
                        ORDER BY features.frontier_id,
                                 decision.evaluated_at DESC,
                                 decision.decision_id DESC
                    ), eligible AS (
                        SELECT latest.frontier_id
                        FROM latest_decision AS latest
                        WHERE (latest.reason_codes && ARRAY[
                                  'POLICY_CHANGED',
                                  'POLICY_LOCALIZATION_PENDING'
                              ]::text[]
                              OR COALESCE(
                                  latest.features ->> 'localization_status',
                                  'NOT_REQUIRED'
                              ) NOT IN ('READY', 'NOT_REQUIRED'))
                          AND EXISTS (
                              SELECT 1
                              FROM jsonb_array_elements_text(
                                  COALESCE(
                                      latest.features -> 'detected_languages',
                                      '[]'::jsonb
                                  ) || COALESCE(
                                      latest.features -> 'declared_languages',
                                      '[]'::jsonb
                                  )
                              ) AS observed_language(value)
                              WHERE split_part(
                                  lower(observed_language.value), '-', 1
                              ) = :language
                          )
                    )
                    UPDATE frontier_item AS item
                    SET state = 'RETRY_SCHEDULED', next_attempt_at = now(),
                        last_reason_code = 'POLICY_LOCALIZATION_READY',
                        updated_at = now()
                    FROM eligible
                    WHERE item.frontier_id = eligible.frontier_id
                      AND (CAST(:frontier_id AS text) IS NULL
                           OR item.frontier_id = :frontier_id)
                      AND item.state IN (
                          'SKIP', 'RECHECK', 'EXPLORE', 'EXPANDED'
                      )
                      AND COALESCE((
                          SELECT command.command_type
                          FROM frontier_operator_command AS command
                          WHERE command.frontier_id = item.frontier_id
                            AND command.command_type IN ('ACCEPT', 'REJECT')
                          ORDER BY command.recorded_at DESC, command.command_id DESC
                          LIMIT 1
                      ), '') <> 'REJECT'
                """),
                {
                    "policy_id": policy_id,
                    "version": version,
                    "language": language,
                    "frontier_id": frontier_id,
                },
            ).rowcount
        )

    def active_exploration_policy(self) -> ExplorationPolicy:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text("""
                        SELECT policy_id, version, definition, pms_policy_ref
                        FROM exploration_policy WHERE state = 'ACTIVE'
                    """)
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise RuntimeError("ACTIVE_EXPLORATION_POLICY_NOT_FOUND")
        if self.policy_management_required and row["pms_policy_ref"] is None:
            raise RuntimeError("PMS_POLICY_PROJECTION_REQUIRED")
        definition = validate_policy_definition(dict(row["definition"]))
        return ExplorationPolicy(
            str(row["policy_id"]),
            int(row["version"]),
            definition,
            str(row["pms_policy_ref"]) if row["pms_policy_ref"] else None,
        )

    def localized_subject_profile(
        self, policy: ExplorationPolicy, language: str
    ) -> dict[str, Any]:
        return self._localized_profile(policy, language)

    def _localized_profile(
        self, policy: ExplorationPolicy, language: str
    ) -> dict[str, Any]:
        table = "localized_subject_profile"
        try:
            context = language_context(language)
        except ValueError as error:
            raise ValueError("localized profile language is invalid") from error
        normalized_language = context.canonical_language
        if not normalized_language or len(normalized_language) > 35:
            raise ValueError("localized profile language is invalid")
        source = _localization_source(policy)
        if source is None:
            return {"state": "NOT_REQUIRED", "language": normalized_language}
        typed_profile, source_profile_ref = source
        source_language = canonical_language(str(typed_profile["source_language"]))
        localized_profile: dict[str, object] | None = None
        localization_ref: str | None = None
        translator_ref: str | None = None
        request_payload: dict[str, object] | None = None
        response_payload: dict[str, object] | None = None
        state = "PENDING"
        if normalized_language == source_language:
            localized_profile = {
                "subject_area": typed_profile["subject_area"],
                "positive_terms": typed_profile["positive_terms"],
                "excluded_terms": typed_profile["excluded_terms"],
                "excluded_topics": typed_profile["excluded_topics"],
            }
            localization_bytes = json.dumps(
                localized_profile,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
            localization_ref = (
                "sha256:" + hashlib.sha256(localization_bytes).hexdigest()
            )
            translator_ref = "identity:v1"
            request_payload = {
                "source_language": source_language,
                "target_language": normalized_language,
                "profile": localized_profile,
            }
            response_payload = {"profile": localized_profile}
            state = "READY"
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(
                text(f"""
                    INSERT INTO {table} (
                        policy_id, version, language, state,
                        source_profile_ref, translator_ref, localized_profile,
                        localization_ref, request_payload, response_payload,
                        next_attempt_at
                    ) VALUES (
                        :policy_id, :version, :language, :state,
                        :source_profile_ref, :translator_ref,
                        CAST(:localized_profile AS jsonb), :localization_ref,
                        CAST(:request_payload AS jsonb),
                        CAST(:response_payload AS jsonb), :next_attempt_at
                    ) ON CONFLICT (policy_id, version, language) DO NOTHING
                """),
                {
                    "policy_id": policy.policy_id,
                    "version": policy.version,
                    "language": normalized_language,
                    "state": state,
                    "source_profile_ref": source_profile_ref,
                    "translator_ref": translator_ref,
                    "localized_profile": (
                        json.dumps(localized_profile, ensure_ascii=False)
                        if localized_profile is not None
                        else None
                    ),
                    "localization_ref": localization_ref,
                    "request_payload": (
                        json.dumps(request_payload, ensure_ascii=False)
                        if request_payload is not None
                        else None
                    ),
                    "response_payload": (
                        json.dumps(response_payload, ensure_ascii=False)
                        if response_payload is not None
                        else None
                    ),
                    "next_attempt_at": now,
                },
            )
            if state == "PENDING" and policy.pms_policy_ref is not None:
                from base_screening.policy_projection import (
                    enqueue_localization_request,
                )

                enqueue_localization_request(connection, policy, normalized_language)
            row = (
                connection.execute(
                    text(f"""
                        SELECT policy_id, version, language, state,
                               source_profile_ref, translator_ref,
                               localized_profile, localization_ref,
                               response_payload, error_code, attempt_count,
                               next_attempt_at,
                               created_at, updated_at
                        FROM {table}
                        WHERE policy_id = :policy_id AND version = :version
                          AND language = :language
                    """),
                    {
                        "policy_id": policy.policy_id,
                        "version": policy.version,
                        "language": normalized_language,
                    },
                )
                .mappings()
                .one()
            )
        result = self._json_mapping(row)
        from base_screening.profile_localization import partial_localized_profile

        result["purpose"] = "SUBJECT"
        result["partial_profile"] = partial_localized_profile(row["response_payload"])
        result["requested_language"] = context.original_tag
        result["language_context"] = context.as_dict()
        result["inherited_from"] = (
            normalized_language if context.original_tag != normalized_language else None
        )
        return result

    def content_change_features(
        self,
        frontier_id: str,
        content_digest: str,
        observed_at: datetime,
    ) -> dict[str, int | None]:
        with self._engine.connect() as connection:
            latest = (
                connection.execute(
                    text("""
                        SELECT content_digest, observed_at
                        FROM frontier_triage_result
                        WHERE frontier_id = :frontier_id
                        ORDER BY observed_at DESC
                        LIMIT 1
                    """),
                    {"frontier_id": frontier_id},
                )
                .mappings()
                .one_or_none()
            )
            if latest is None:
                return {
                    "last_change_interval_hours": None,
                    "unchanged_for_days": None,
                }
            if latest["content_digest"] != content_digest:
                elapsed = observed_at - latest["observed_at"]
                return {
                    "last_change_interval_hours": max(
                        0,
                        int(elapsed.total_seconds() // 3600),
                    ),
                    "unchanged_for_days": 0,
                }
            streak_started_at = connection.execute(
                text("""
                    SELECT min(observed_at)
                    FROM frontier_triage_result
                    WHERE frontier_id = :frontier_id
                      AND content_digest = :content_digest
                      AND observed_at > COALESCE(
                          (
                              SELECT max(observed_at)
                              FROM frontier_triage_result
                              WHERE frontier_id = :frontier_id
                                AND content_digest <> :content_digest
                          ),
                          '-infinity'::timestamptz
                      )
                """),
                {
                    "frontier_id": frontier_id,
                    "content_digest": content_digest,
                },
            ).scalar_one()
        elapsed = observed_at - streak_started_at
        return {
            "last_change_interval_hours": None,
            "unchanged_for_days": max(0, elapsed.days),
        }

    def accept(self, batch: DeltaBatch, coordinate: KafkaCoordinate) -> bool:
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,3))"),
                    {"zone": batch.zone_name},
                )
                existing = (
                    connection.execute(
                        text("""
                        SELECT event_digest
                        FROM inbox_event WHERE inbox_id = :inbox_id
                    """),
                        {"inbox_id": batch.inbox_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if existing is not None:
                    if existing["event_digest"] != batch.event_digest:
                        raise InputConflictError("EVENT_IDENTITY_CONFLICT")
                    return False

                connection.execute(
                    text("""
                        INSERT INTO inbox_event (
                            inbox_id, event_id, event_source, event_digest,
                            payload, kafka_topic, kafka_partition, kafka_offset
                        ) VALUES (
                            :inbox_id, :event_id, :event_source, :event_digest,
                            :payload, :topic, :partition, :offset
                        )
                    """),
                    {
                        "inbox_id": batch.inbox_id,
                        "event_id": batch.event_id,
                        "event_source": batch.event_source,
                        "event_digest": batch.event_digest,
                        "payload": batch.raw,
                        "topic": coordinate.topic,
                        "partition": coordinate.partition,
                        "offset": coordinate.offset,
                    },
                )
                # A verified full baseline resolves older address state, not
                # missing history. Retain late historical input without making
                # a gapped old revision look complete or resurrecting addresses.
                baseline_clock = connection.execute(
                    text(
                        "SELECT max(revision_recorded_at) FROM zone_snapshot_job "
                        "WHERE zone_name=:zone AND state='COMPLETE'"
                    ),
                    {"zone": batch.zone_name},
                ).scalar_one_or_none()
                batch_clock = datetime.fromisoformat(
                    json.loads(batch.raw)["data"]["recorded_at"].replace("Z", "+00:00")
                )
                if baseline_clock is not None and batch_clock <= baseline_clock:
                    return True
                self._check_batch_continuity(connection, batch)
                connection.execute(
                    text("""
                        INSERT INTO delta_batch (
                            delta_batch_id, inbox_id, zone_name, revision_id,
                            revision_digest, batch_index, is_last_batch,
                            change_count
                        ) VALUES (
                            :delta_batch_id, :inbox_id, :zone_name, :revision_id,
                            :revision_digest, :batch_index, :is_last_batch,
                            :change_count
                        )
                    """),
                    {
                        "delta_batch_id": batch.delta_batch_id,
                        "inbox_id": batch.inbox_id,
                        "zone_name": batch.zone_name,
                        "revision_id": batch.revision_id,
                        "revision_digest": batch.revision_digest,
                        "batch_index": batch.batch_index,
                        "is_last_batch": batch.is_last_batch,
                        "change_count": len(batch.changes),
                    },
                )
                recorded = json.loads(batch.raw)["data"]["recorded_at"]
                connection.execute(
                    text(
                        "INSERT INTO zone_revision_clock(revision_id,recorded_at) "
                        "VALUES (:revision,CAST(:stamp AS timestamptz)) ON CONFLICT"
                        " DO NOTHING"
                    ),
                    {"revision": batch.revision_id, "stamp": recorded},
                )
                pending_snapshot = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM zone_snapshot_job WHERE "
                        "zone_name=:zone AND state NOT IN "
                        "('COMPLETE','FAILED_INTEGRITY'))"
                    ),
                    {"zone": batch.zone_name},
                ).scalar_one()
                baseline = connection.execute(
                    text(
                        "SELECT max(revision_recorded_at) FROM zone_snapshot_job "
                        "WHERE zone_name=:zone AND state='COMPLETE'"
                    ),
                    {"zone": batch.zone_name},
                ).scalar_one_or_none()
                if pending_snapshot:
                    connection.execute(
                        text(
                            "INSERT INTO "
                            "zone_deferred_delta(inbox_id,zone_name,recorded_at,batch_index)"
                            " VALUES (:id,:zone,CAST(:stamp AS timestamptz),:idx) "
                            "ON CONFLICT DO NOTHING"
                        ),
                        {
                            "id": batch.inbox_id,
                            "zone": batch.zone_name,
                            "stamp": recorded,
                            "idx": batch.batch_index,
                        },
                    )
                elif (
                    baseline is None
                    or datetime.fromisoformat(recorded.replace("Z", "+00:00"))
                    > baseline
                ):
                    self._apply_changes(connection, batch)
                connection.execute(
                    text("""
                        INSERT INTO zone_revision_progress (
                            zone_name, revision_id, revision_digest,
                            previous_revision_id, previous_revision_digest,
                            last_batch_index, final_batch_seen,
                            received_batches, received_changes
                        ) VALUES (
                            :zone_name, :revision_id, :revision_digest,
                            :previous_revision_id, :previous_revision_digest,
                            :batch_index, :is_last_batch, 1, :change_count
                        )
                        ON CONFLICT (zone_name, revision_id) DO UPDATE SET
                            last_batch_index = EXCLUDED.last_batch_index,
                            final_batch_seen = EXCLUDED.final_batch_seen,
                            received_batches =
                                zone_revision_progress.received_batches + 1,
                            received_changes =
                                zone_revision_progress.received_changes
                                + EXCLUDED.received_changes,
                            updated_at = now()
                    """),
                    {
                        "zone_name": batch.zone_name,
                        "revision_id": batch.revision_id,
                        "revision_digest": batch.revision_digest,
                        "previous_revision_id": batch.previous_revision_id,
                        "previous_revision_digest": batch.previous_revision_digest,
                        "batch_index": batch.batch_index,
                        "is_last_batch": batch.is_last_batch,
                        "change_count": len(batch.changes),
                    },
                )
        except IntegrityError as error:
            raise InputConflictError("DELTA_BATCH_IDENTITY_CONFLICT") from error
        return True

    def quarantine(
        self,
        coordinate: KafkaCoordinate,
        raw: bytes,
        error_code: str,
    ) -> None:
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    text("""
                    SELECT payload_digest, error_code FROM quarantined_event
                    WHERE kafka_topic = :topic AND kafka_partition = :partition
                      AND kafka_offset = :offset
                """),
                    {
                        "topic": coordinate.topic,
                        "partition": coordinate.partition,
                        "offset": coordinate.offset,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                if existing["payload_digest"] != digest:
                    raise InputConflictError("QUARANTINE_COORDINATE_CONFLICT")
                return
            connection.execute(
                text("""
                    INSERT INTO quarantined_event (
                        kafka_topic, kafka_partition, kafka_offset,
                        payload_digest, error_code
                    ) VALUES (:topic, :partition, :offset, :digest, :error_code)
                """),
                {
                    "topic": coordinate.topic,
                    "partition": coordinate.partition,
                    "offset": coordinate.offset,
                    "digest": digest,
                    "error_code": error_code,
                },
            )

    def resolve_quarantine(
        self,
        coordinate: KafkaCoordinate,
        raw: bytes,
        resolution_code: str,
    ) -> bool:
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        normalized_code = resolution_code.strip()
        if not normalized_code or len(normalized_code) > 128:
            raise ValueError("QUARANTINE_RESOLUTION_CODE_INVALID")
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    text("""
                    SELECT payload_digest, resolved_at, resolution_code
                    FROM quarantined_event
                    WHERE kafka_topic = :topic AND kafka_partition = :partition
                      AND kafka_offset = :offset
                    FOR UPDATE
                """),
                    {
                        "topic": coordinate.topic,
                        "partition": coordinate.partition,
                        "offset": coordinate.offset,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if existing is None:
                raise KeyError("QUARANTINE_COORDINATE_NOT_FOUND")
            if existing["payload_digest"] != digest:
                raise InputConflictError("QUARANTINE_COORDINATE_CONFLICT")
            if existing["resolved_at"] is not None:
                if existing["resolution_code"] != normalized_code:
                    raise InputConflictError("QUARANTINE_RESOLUTION_CONFLICT")
                return False
            connection.execute(
                text("""
                    UPDATE quarantined_event
                    SET resolved_at = now(), resolution_code = :resolution_code
                    WHERE kafka_topic = :topic AND kafka_partition = :partition
                      AND kafka_offset = :offset
                """),
                {
                    "topic": coordinate.topic,
                    "partition": coordinate.partition,
                    "offset": coordinate.offset,
                    "resolution_code": normalized_code,
                },
            )
        return True

    def overview(self) -> dict[str, Any]:
        from base_screening.object_counts import object_counts
        from base_screening.technical_rechecks import (
            technical_recheck_progress,
        )
        from base_screening.transfer_statistics import transfer_counts

        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            connection.execute(text("SET LOCAL jit=off"))
            retained_counts = object_counts(connection)
            accepted = retained_counts["accepted_events"]
            quarantined = retained_counts["quarantined_events"]
            zone_stats = list(
                connection.execute(
                    text("""
                        SELECT zone_name, total_delegations, active_delegations
                        FROM crawler_zone_domain_stat
                    """)
                ).mappings()
            )
            if not zone_stats:
                zone_stats = list(
                    connection.execute(
                        text("""
                            SELECT zone_name,
                                   count(*) AS total_delegations,
                                   count(*) FILTER (WHERE active)
                                       AS active_delegations
                            FROM domain_delegation GROUP BY zone_name
                        """)
                    ).mappings()
                )
            active = sum(int(row["active_delegations"]) for row in zone_stats)
            removed = sum(
                int(row["total_delegations"]) - int(row["active_delegations"])
                for row in zone_stats
            )
            states = list(
                connection.execute(
                    text("""
                        SELECT item.state, count(*) AS total
                        FROM frontier_item AS item
                        WHERE EXISTS (
                            SELECT 1
                            FROM frontier_provenance AS provenance
                            WHERE provenance.frontier_id = item.frontier_id
                              AND provenance.active
                              AND provenance.origin_kind =
                                  'ZONE_INGESTION_DOMAIN'
                        )
                          AND EXISTS (
                            SELECT 1
                            FROM domain_delegation AS delegation
                            WHERE delegation.domain_name = item.domain_name
                              AND delegation.active
                        )
                        GROUP BY item.state
                    """)
                ).mappings()
            )
            triage_progress = (
                connection.execute(
                    text("""
                    SELECT completed_domains,
                           (
                               SELECT count(*) FROM crawler_triaged_domain
                               WHERE first_completed_at >= now() - interval '1 hour'
                           ) AS completed_last_hour,
                           (
                               SELECT count(*) FROM crawler_triaged_domain
                               WHERE first_completed_at >= now() - interval '24 hours'
                           ) AS completed_last_24_hours,
                           (
                               SELECT max(last_completed_at)
                               FROM crawler_triaged_domain
                           ) AS last_completed_at
                    FROM crawler_triage_completion_stat
                    WHERE stat_key = 'TOTAL'
                """)
                )
                .mappings()
                .one_or_none()
            )
            if triage_progress is None:
                triage_progress = (
                    connection.execute(
                        text("""
                        SELECT count(DISTINCT frontier_id) AS completed_domains,
                               count(DISTINCT frontier_id) FILTER (
                                   WHERE observed_at >= now() - interval '1 hour'
                               ) AS completed_last_hour,
                               count(DISTINCT frontier_id) FILTER (
                                   WHERE observed_at >= now() - interval '24 hours'
                               ) AS completed_last_24_hours,
                               max(observed_at) AS last_completed_at
                        FROM frontier_triage_result
                    """)
                    )
                    .mappings()
                    .one()
                )
            technical_rechecks = technical_recheck_progress(connection)
            coverage: dict[str, dict[str, int | str]] = {}
            for row in zone_stats:
                zone_name = str(row["zone_name"])
                zone_domains = int(row["active_delegations"])
                coverage[zone_name] = {
                    "zone_name": zone_name,
                    "total_domains": zone_domains,
                    "zone_file_domains": zone_domains,
                }
            frontier_domains_by_zone = sorted(
                coverage.values(),
                key=lambda item: (-int(item["total_domains"]), str(item["zone_name"])),
            )
            revisions = (
                connection.execute(
                    text("""
                    SELECT count(*) AS total,
                           count(*) FILTER (WHERE final_batch_seen) AS complete
                    FROM zone_revision_progress
                """)
                )
                .mappings()
                .one()
            )
            revision_items = connection.execute(
                text("""
                    SELECT zone_name, revision_id, last_batch_index,
                           final_batch_seen, received_batches,
                           received_changes, updated_at
                    FROM zone_revision_progress
                    ORDER BY updated_at DESC, zone_name, revision_id
                """)
            ).mappings()
            snapshots = retained_counts["snapshots"]
            feature_sets = retained_counts["feature_sets"]
            active_policy = connection.execute(
                text("""
                    SELECT policy_id || ':' || version
                    FROM exploration_policy WHERE state = 'ACTIVE'
                """)
            ).scalar_one_or_none()
            localizations = connection.execute(
                text("""
                    SELECT state, count(*) AS total
                    FROM localized_subject_profile
                    WHERE language = split_part(language, '-', 1)
                    GROUP BY state
                """)
            ).mappings()
            localization_oldest_open_seconds = connection.execute(
                text("""
                    SELECT COALESCE(
                        EXTRACT(EPOCH FROM now() - min(created_at)), 0
                    )
                    FROM localized_subject_profile
                    WHERE language = split_part(language, '-', 1)
                      AND state IN ('PENDING', 'RETRY_SCHEDULED', 'RUNNING')
                """)
            ).scalar_one()
            pending_outbox = connection.execute(
                text("SELECT count(*) FROM outbox_event WHERE state = 'PENDING'")
            ).scalar_one()
            pending_transfers, published_transfers = transfer_counts(connection)
            route_counts = (
                connection.execute(
                    text("""
                        WITH routed AS MATERIALIZED (
                            SELECT item.state, item.skip_recheck_stage,
                                   item.last_reason_code,
                                   item.processing_completed_at,
                                   EXISTS (
                                       SELECT 1
                                       FROM cascade_dispatch AS dispatch
                                       WHERE dispatch.frontier_id = item.frontier_id
                                         AND dispatch.state NOT IN (
                                             'CANCEL_PENDING', 'CANCELLED'
                                         )
                                   ) AS active_dispatch
                            FROM frontier_item AS item
                            WHERE EXISTS (
                                SELECT 1
                                FROM frontier_provenance AS provenance
                                WHERE provenance.frontier_id = item.frontier_id
                                  AND provenance.active
                                  AND provenance.origin_kind =
                                      'ZONE_INGESTION_DOMAIN'
                            )
                              AND EXISTS (
                                SELECT 1
                                FROM domain_delegation AS delegation
                                WHERE delegation.domain_name = item.domain_name
                                  AND delegation.active
                            )
                        )
                        SELECT
                            count(*) FILTER (WHERE active_dispatch) AS forwarded,
                            count(*) FILTER (
                                WHERE NOT active_dispatch
                                  AND skip_recheck_stage IS NULL
                                  AND (state = ANY(:incoming_states)
                                       OR (state = 'RECHECK' AND COALESCE(
                                           last_reason_code, ''
                                       ) = ANY(:waiting_reasons)))
                            ) AS incoming,
                            count(*) FILTER (
                                WHERE NOT active_dispatch
                                  AND (
                                      skip_recheck_stage IS NOT NULL
                                      OR NOT (state = ANY(:incoming_states)
                                          OR (state = 'RECHECK' AND COALESCE(
                                              last_reason_code, ''
                                          ) = ANY(:waiting_reasons)))
                                  )
                            ) AS rejected,
                            count(*) FILTER (
                                WHERE active_dispatch
                                  AND processing_completed_at
                                      >= now() - interval '1 hour'
                            ) AS forwarded_last_hour,
                            count(*) FILTER (
                                WHERE NOT active_dispatch
                                  AND (skip_recheck_stage IS NOT NULL
                                       OR NOT (state = ANY(:incoming_states)
                                           OR (state = 'RECHECK' AND COALESCE(
                                               last_reason_code, ''
                                           ) = ANY(:waiting_reasons))))
                                  AND processing_completed_at
                                      >= now() - interval '1 hour'
                            ) AS rejected_last_hour,
                            count(*) FILTER (
                                WHERE active_dispatch
                                  AND processing_completed_at
                                      >= now() - interval '24 hours'
                            ) AS forwarded_last_24_hours,
                            count(*) FILTER (
                                WHERE NOT active_dispatch
                                  AND (skip_recheck_stage IS NOT NULL
                                       OR NOT (state = ANY(:incoming_states)
                                           OR (state = 'RECHECK' AND COALESCE(
                                               last_reason_code, ''
                                           ) = ANY(:waiting_reasons))))
                                  AND processing_completed_at
                                      >= now() - interval '24 hours'
                            ) AS rejected_last_24_hours
                        FROM routed
                    """),
                    {
                        "incoming_states": list(_INCOMING_ROUTE_STATES),
                        "waiting_reasons": list(_WAITING_ROUTE_REASONS),
                    },
                )
                .mappings()
                .one()
            )
            queue_status = (
                connection.execute(
                    text("""
                    SELECT now() AS observed_at,
                           EXISTS (
                               SELECT 1 FROM process_worker_snapshot
                               WHERE role = 'triage'
                                 AND heartbeat_at > now() - interval '1 minute'
                           ) AND EXISTS (
                               SELECT 1 FROM process_control
                               WHERE role = 'triage'
                                 AND desired_state = 'RUNNING'
                           ) AS processing_active
                """)
                )
                .mappings()
                .one()
            )
        frontier_by_state = {str(row["state"]): int(row["total"]) for row in states}
        frontier_by_route = {
            "incoming": int(route_counts["incoming"]),
            "forwarded": int(route_counts["forwarded"]),
            "rejected": int(route_counts["rejected"]),
        }
        queue_depth = frontier_by_route["incoming"]
        processing_progress = {
            name: int(route_counts[name])
            for name in (
                "forwarded_last_hour",
                "rejected_last_hour",
                "forwarded_last_24_hours",
                "rejected_last_24_hours",
            )
        }
        processing_progress["completed_last_hour"] = (
            processing_progress["forwarded_last_hour"]
            + processing_progress["rejected_last_hour"]
        )
        processing_progress["completed_last_24_hours"] = (
            processing_progress["forwarded_last_24_hours"]
            + processing_progress["rejected_last_24_hours"]
        )
        return {
            "accepted_events": int(accepted),
            "quarantined_events": int(quarantined),
            "active_delegations": int(active),
            "removed_delegations": int(removed),
            "frontier_by_state": frontier_by_state,
            "frontier_by_route": frontier_by_route,
            "processing_progress": processing_progress,
            "queue": {
                "depth": queue_depth,
                "processing_active": bool(queue_status["processing_active"]),
                "observed_at": queue_status["observed_at"].isoformat(),
            },
            "technical_rechecks": technical_rechecks,
            "triage_progress": {
                "completed_domains": int(triage_progress["completed_domains"]),
                "completed_last_hour": int(triage_progress["completed_last_hour"]),
                "completed_last_24_hours": int(
                    triage_progress["completed_last_24_hours"]
                ),
                "last_completed_at": (
                    triage_progress["last_completed_at"].isoformat()
                    if triage_progress["last_completed_at"] is not None
                    else None
                ),
            },
            "frontier_domains_by_zone": frontier_domains_by_zone,
            "revisions_seen": int(revisions["total"]),
            "revisions_complete": int(revisions["complete"]),
            "zone_revisions": [self._json_mapping(row) for row in revision_items],
            "snapshots": int(snapshots),
            "feature_sets": int(feature_sets),
            "active_exploration_policy": active_policy,
            "localizations_by_state": {
                str(row["state"]): int(row["total"]) for row in localizations
            },
            "localization_oldest_open_seconds": max(
                0, int(localization_oldest_open_seconds)
            ),
            "pending_outbox": int(pending_outbox),
            "pending_transfers": int(pending_transfers),
            "published_transfers": int(published_transfers),
        }

    def workers(self) -> tuple[dict[str, Any], ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text("""
                    SELECT worker.worker_id, worker.heartbeat_at,
                           CASE WHEN item.frontier_id IS NOT NULL
                               THEN worker.current_frontier_id ELSE NULL
                           END AS current_frontier_id,
                           worker.draining,
                           CASE
                               WHEN worker.draining THEN 'DRAINING'
                               WHEN item.frontier_id IS NOT NULL THEN 'BUSY'
                               ELSE 'IDLE'
                           END AS state
                    FROM frontier_worker AS worker
                    LEFT JOIN frontier_item AS item
                      ON item.frontier_id = worker.current_frontier_id
                     AND item.worker_id = worker.worker_id
                     AND item.state IN ('RUNNING', 'EXPLORING')
                     AND item.lease_expires_at >= now()
                    WHERE worker.heartbeat_at >= now() - interval '1 minute'
                    ORDER BY worker.worker_id
                """)
            ).mappings()
        return tuple(self._json_mapping(row) for row in rows)

    def set_worker_draining(self, worker_id: str, *, draining: bool) -> dict[str, Any]:
        if not worker_id or len(worker_id) > 255:
            raise ValueError("worker id is invalid")
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    text("""
                        UPDATE frontier_worker SET draining = :draining
                        WHERE worker_id = :worker_id
                          AND heartbeat_at >= now() - interval '1 minute'
                        RETURNING worker_id, heartbeat_at,
                                  current_frontier_id, draining
                    """),
                    {"worker_id": worker_id, "draining": draining},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise KeyError(worker_id)
        return self._json_mapping(row)

    def unregister_worker(self, worker_id: str) -> None:
        if not worker_id or len(worker_id) > 255:
            raise ValueError("worker id is invalid")
        with self._engine.begin() as connection:
            connection.execute(
                text("DELETE FROM frontier_worker WHERE worker_id = :worker_id"),
                {"worker_id": worker_id},
            )

    def pending_outbox(self, limit: int) -> tuple[OutboxRecord, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text("""
                    SELECT event_id, topic, partition_key, payload
                    FROM outbox_event WHERE state='PENDING'
                    ORDER BY created_at LIMIT :limit
                """),
                {"limit": limit},
            ).mappings()
        return tuple(
            OutboxRecord(
                str(row["event_id"]),
                str(row["topic"]),
                str(row["partition_key"]),
                bytes(row["payload"]),
            )
            for row in rows
        )

    def mark_outbox_published(self, event_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE outbox_event SET state='PUBLISHED',
                        published_at=now(), attempt_count=attempt_count+1,
                        last_error_code=NULL
                    WHERE event_id=:event_id
                """),
                {"event_id": event_id},
            )

    def mark_outbox_failed(self, event_id: str, error_code: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                text("""UPDATE outbox_event SET attempt_count=attempt_count+1,
                last_error_code=:error_code WHERE event_id=:event_id"""),
                {"event_id": event_id, "error_code": error_code},
            )

    def reschedule_frontier(
        self,
        frontier_id: str,
        *,
        actor_id: str,
        idempotency_key: str,
        next_attempt_at: datetime | None,
        reason_code: str,
        rationale: str,
    ) -> dict[str, Any]:
        if (
            not frontier_id
            or not actor_id
            or not idempotency_key
            or len(actor_id) > 255
            or len(idempotency_key) > 200
            or reason_code not in _FRONTIER_RESCHEDULE_REASONS
            or len(rationale) > 2000
        ):
            raise ValueError("frontier reschedule parameters are invalid")
        if next_attempt_at is not None and (
            next_attempt_at.tzinfo is None or next_attempt_at.utcoffset() is None
        ):
            raise ValueError("next_attempt_at must include a timezone")
        normalized_rationale = rationale.strip()
        request_payload = {
            "frontier_id": frontier_id,
            "next_attempt_at": (
                next_attempt_at.isoformat() if next_attempt_at is not None else None
            ),
            "reason_code": reason_code,
            "rationale": normalized_rationale,
        }
        request_bytes = json.dumps(
            request_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        request_digest = "sha256:" + hashlib.sha256(request_bytes).hexdigest()
        scheduled_for = next_attempt_at or datetime.now().astimezone()
        with self._engine.begin() as connection:
            replay = (
                connection.execute(
                    text("""
                        SELECT request_digest, frontier_id
                        FROM frontier_operator_command
                        WHERE actor_id = :actor_id AND idempotency_key = :key
                    """),
                    {"actor_id": actor_id, "key": idempotency_key},
                )
                .mappings()
                .one_or_none()
            )
            if replay is not None:
                if (
                    replay["request_digest"] != request_digest
                    or replay["frontier_id"] != frontier_id
                ):
                    raise InputConflictError("IDEMPOTENCY_KEY_CONFLICT")
            else:
                item = (
                    connection.execute(
                        text("""
                            SELECT state, next_attempt_at,
                                   EXISTS (
                                       SELECT 1 FROM frontier_provenance
                                       WHERE frontier_id = :frontier_id
                                         AND active
                                         AND origin_kind =
                                             'ZONE_INGESTION_DOMAIN'
                                   ) AS has_active_provenance
                            FROM frontier_item
                            WHERE frontier_id = :frontier_id
                              AND EXISTS (
                                  SELECT 1 FROM domain_delegation
                                  WHERE domain_name = frontier_item.domain_name
                                    AND active
                              )
                            FOR UPDATE
                        """),
                        {"frontier_id": frontier_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if item is None:
                    raise KeyError(frontier_id)
                if item["state"] in {"RUNNING", "EXPLORING"}:
                    raise ValueError("frontier item has an active lease")
                if not item["has_active_provenance"]:
                    raise ValueError(
                        "frontier item has no active authorized provenance"
                    )
                command_id = str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        "urn:aelev:crawler-frontier-command:"
                        + json.dumps(
                            [actor_id, idempotency_key],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    )
                )
                inserted_command = connection.execute(
                    text("""
                        INSERT INTO frontier_operator_command (
                            command_id, actor_id, idempotency_key,
                            request_digest, request_payload, frontier_id, command_type,
                            reason_code, rationale, scheduled_for,
                            previous_state, previous_next_attempt_at
                        ) VALUES (
                            :command_id, :actor_id, :key,
                            :request_digest, CAST(:request_payload AS jsonb),
                            :frontier_id, 'RESCHEDULE',
                            :reason_code, :rationale, :scheduled_for,
                            :previous_state, :previous_next_attempt_at
                        )
                        ON CONFLICT (actor_id, idempotency_key) DO NOTHING
                        RETURNING command_id
                    """),
                    {
                        "command_id": command_id,
                        "actor_id": actor_id,
                        "key": idempotency_key,
                        "request_digest": request_digest,
                        "request_payload": request_bytes.decode(),
                        "frontier_id": frontier_id,
                        "reason_code": reason_code,
                        "rationale": normalized_rationale,
                        "scheduled_for": scheduled_for,
                        "previous_state": item["state"],
                        "previous_next_attempt_at": item["next_attempt_at"],
                    },
                ).scalar_one_or_none()
                if inserted_command is None:
                    concurrent_replay = (
                        connection.execute(
                            text("""
                                SELECT request_digest, frontier_id
                                FROM frontier_operator_command
                                WHERE actor_id = :actor_id
                                  AND idempotency_key = :key
                            """),
                            {"actor_id": actor_id, "key": idempotency_key},
                        )
                        .mappings()
                        .one()
                    )
                    if (
                        concurrent_replay["request_digest"] != request_digest
                        or concurrent_replay["frontier_id"] != frontier_id
                    ):
                        raise InputConflictError("IDEMPOTENCY_KEY_CONFLICT")
                else:
                    connection.execute(
                        text("""
                            UPDATE frontier_item SET
                                state = 'RETRY_SCHEDULED',
                                next_attempt_at = :scheduled_for,
                                worker_id = NULL,
                                lease_expires_at = NULL,
                                last_reason_code = 'OPERATOR_RESCHEDULED',
                                updated_at = now()
                            WHERE frontier_id = :frontier_id
                        """),
                        {
                            "frontier_id": frontier_id,
                            "scheduled_for": scheduled_for,
                        },
                    )
        return self.frontier_details(frontier_id)

    def reconcile_cancelled_delivery(
        self,
        delivery_id: str,
        *,
        actor_id: str,
        idempotency_key: str,
        expected_generation: int,
        expected_payload_digest: str,
        rationale: str,
    ) -> dict[str, object]:
        from base_screening.delivery_cancellation import reconcile

        return reconcile(
            self._engine,
            delivery_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            expected_generation=expected_generation,
            expected_payload_digest=expected_payload_digest,
            rationale=rationale,
        )

    def record_operator_decision(
        self,
        frontier_id: str,
        *,
        actor_id: str,
        idempotency_key: str,
        action: str,
        rationale: str,
    ) -> dict[str, Any]:
        if (
            not frontier_id
            or not actor_id
            or not idempotency_key
            or len(actor_id) > 255
            or len(idempotency_key) > 200
            or action not in {"ACCEPT", "REJECT"}
            or len(rationale) > 2000
        ):
            raise ValueError("operator decision parameters are invalid")
        normalized_rationale = rationale.strip()
        request_payload = {
            "frontier_id": frontier_id,
            "action": action,
            "rationale": normalized_rationale,
        }
        request_bytes = json.dumps(
            request_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        request_digest = "sha256:" + hashlib.sha256(request_bytes).hexdigest()
        command_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                "urn:aelev:base-screening-operator-decision:"
                + json.dumps(
                    [actor_id, idempotency_key],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
        )
        with self._engine.begin() as connection:
            replay = (
                connection.execute(
                    text("""
                        SELECT request_digest, frontier_id
                        FROM frontier_operator_command
                        WHERE actor_id = :actor_id AND idempotency_key = :key
                    """),
                    {"actor_id": actor_id, "key": idempotency_key},
                )
                .mappings()
                .one_or_none()
            )
            if replay is not None:
                if (
                    replay["request_digest"] != request_digest
                    or replay["frontier_id"] != frontier_id
                ):
                    raise InputConflictError("IDEMPOTENCY_KEY_CONFLICT")
                return self.frontier_details(frontier_id)
            item = (
                connection.execute(
                    text("""
                        SELECT state, next_attempt_at, skip_recheck_stage,
                               EXISTS (
                                   SELECT 1 FROM frontier_provenance
                                   WHERE frontier_id = :frontier_id
                                     AND active
                                     AND origin_kind =
                                         'ZONE_INGESTION_DOMAIN'
                               ) AS has_active_provenance
                        FROM frontier_item
                        WHERE frontier_id = :frontier_id
                          AND EXISTS (
                              SELECT 1 FROM domain_delegation
                              WHERE domain_name = frontier_item.domain_name
                                AND active
                          )
                        FOR UPDATE
                    """),
                    {"frontier_id": frontier_id},
                )
                .mappings()
                .one_or_none()
            )
            if item is None:
                raise KeyError(frontier_id)
            if action == "ACCEPT" and not item["has_active_provenance"]:
                raise ValueError("frontier item has no active authorized provenance")
            basis_decision_id = connection.execute(
                text("""
                    SELECT decision.decision_id
                    FROM frontier_policy_decision AS decision
                    JOIN frontier_feature_set AS features USING(feature_set_id)
                    JOIN exploration_policy AS policy
                      ON policy.policy_id = decision.policy_id
                     AND policy.version = decision.version
                    WHERE features.frontier_id = :frontier_id
                      AND policy.state = 'ACTIVE'
                      AND policy.pms_policy_ref IS NOT NULL
                      AND jsonb_typeof(decision.semantic_evidence->'request') = 'object'
                      AND EXISTS (
                          SELECT 1 FROM document_snapshot AS snapshot
                          WHERE snapshot.frontier_id = :frontier_id
                            AND snapshot.content_digest = features.content_digest
                      )
                    ORDER BY decision.evaluated_at DESC, decision.decision_id DESC
                    LIMIT 1
                    FOR SHARE OF decision
                """),
                {"frontier_id": frontier_id},
            ).scalar_one_or_none()
            previous = (
                connection.execute(
                    text("""
                        SELECT command_id, command_type
                        FROM frontier_operator_command
                        WHERE frontier_id = :frontier_id
                          AND command_type IN ('ACCEPT','REJECT')
                        ORDER BY recorded_at DESC, command_id DESC
                        LIMIT 1
                        FOR SHARE
                    """),
                    {"frontier_id": frontier_id},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None and previous["command_type"] == action:
                raise ValueError("OPERATOR_DECISION_UNCHANGED")
            connection.execute(
                text("""
                    INSERT INTO frontier_operator_command (
                        command_id, actor_id, idempotency_key,
                        request_digest, request_payload, frontier_id, command_type,
                        reason_code, rationale, scheduled_for,
                        previous_state, previous_next_attempt_at,
                        basis_decision_id, supersedes_command_id
                    ) VALUES (
                        :command_id, :actor_id, :key,
                        :request_digest, CAST(:request_payload AS jsonb),
                        :frontier_id, :action, :reason_code, :rationale, now(),
                        :previous_state, :previous_next_attempt_at,
                        :basis_decision_id, :supersedes_command_id
                    )
                """),
                {
                    "command_id": command_id,
                    "actor_id": actor_id,
                    "key": idempotency_key,
                    "request_digest": request_digest,
                    "request_payload": request_bytes.decode(),
                    "frontier_id": frontier_id,
                    "action": action,
                    "reason_code": f"OPERATOR_{action}",
                    "rationale": normalized_rationale,
                    "previous_state": item["state"],
                    "previous_next_attempt_at": item["next_attempt_at"],
                    "basis_decision_id": basis_decision_id,
                    "supersedes_command_id": (
                        previous["command_id"] if previous is not None else None
                    ),
                },
            )
            preserve_active_read = False
            if action == "ACCEPT":
                from base_screening.handoff_dispatch import dispatch_operator_accept

                if basis_decision_id is not None:
                    job_id = dispatch_operator_accept(
                        connection,
                        decision_id=str(basis_decision_id),
                        command_id=command_id,
                    )
                    next_state = "EXPLORE" if job_id is not None else "RECHECK"
                    reason_code = (
                        "OPERATOR_ACCEPTED"
                        if job_id is not None
                        else "POLICY_LOCALIZATION_PENDING"
                    )
                elif item["state"] == "RUNNING":
                    preserve_active_read = True
                    next_state = "RUNNING"
                    reason_code = "OPERATOR_ACCEPT_PENDING_MATERIAL"
                else:
                    next_state = "RECHECK"
                    reason_code = "OPERATOR_ACCEPT_PENDING_MATERIAL"
            else:
                from base_screening.handoff_dispatch import cancel_operator_dispatches

                cancel_operator_dispatches(
                    connection,
                    frontier_id=frontier_id,
                    command_id=command_id,
                )
                next_state = "SKIP"
                reason_code = "OPERATOR_REJECTED"
            operator_skip_stage = (
                str(item["skip_recheck_stage"])
                if action == "REJECT" and item["skip_recheck_stage"] is not None
                else next_skip_recheck_stage(None)
                if action == "REJECT"
                else None
            )
            operator_skip_seconds = (
                skip_recheck_seconds(operator_skip_stage)
                if operator_skip_stage is not None
                else None
            )
            if preserve_active_read:
                connection.execute(
                    text("""
                        UPDATE frontier_item SET
                            skip_recheck_stage = NULL,
                            last_reason_code = :reason_code,
                            updated_at = now()
                        WHERE frontier_id = :frontier_id
                    """),
                    {"reason_code": reason_code, "frontier_id": frontier_id},
                )
            else:
                connection.execute(
                    text("""
                        UPDATE frontier_item SET
                            state = :state,
                            skip_recheck_stage = :skip_recheck_stage,
                            next_attempt_at = CASE
                                WHEN CAST(:skip_recheck_seconds AS integer) IS NOT NULL
                                    THEN now() + make_interval(
                                        secs => CAST(:skip_recheck_seconds AS integer)
                                    )
                                WHEN :schedule_now THEN now()
                                ELSE NULL
                            END,
                            worker_id = NULL,
                            lease_expires_at = NULL,
                            last_reason_code = :reason_code,
                            updated_at = now()
                        WHERE frontier_id = :frontier_id
                    """),
                    {
                        "state": next_state,
                        "schedule_now": next_state == "RECHECK"
                        and reason_code != "POLICY_LOCALIZATION_PENDING",
                        "skip_recheck_stage": operator_skip_stage,
                        "skip_recheck_seconds": operator_skip_seconds,
                        "reason_code": reason_code,
                        "frontier_id": frontier_id,
                    },
                )
        return self.frontier_details(frontier_id)

    def frontier_page(
        self,
        *,
        state: str | None,
        zone_name: str | None,
        domain_prefix: str | None,
        limit: int,
        offset: int,
        scope: str = "all",
        search: str | None = None,
    ) -> tuple[tuple[dict[str, Any], ...], int]:
        """Keep page and filtered count on the same MVCC snapshot."""
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            items = self.frontier_items(
                state=state,
                zone_name=zone_name,
                domain_prefix=domain_prefix,
                limit=limit,
                offset=offset,
                scope=scope,
                search=search,
                _connection=connection,
            )
            total = self.frontier_items_count(
                state=state,
                zone_name=zone_name,
                domain_prefix=domain_prefix,
                scope=scope,
                search=search,
                _connection=connection,
            )
            return items, total

    def frontier_items(
        self,
        *,
        state: str | None,
        zone_name: str | None,
        domain_prefix: str | None,
        limit: int,
        offset: int,
        scope: str = "all",
        search: str | None = None,
        _connection: Connection | None = None,
    ) -> tuple[dict[str, Any], ...]:
        if scope not in {"all", "forwarded", "rejected", "incoming"}:
            raise ValueError("invalid frontier scope")
        query = text("""
            SELECT item.frontier_id, item.url, item.domain_name,
                   item.state, item.priority, item.attempt_count,
                       item.next_attempt_at, item.skip_recheck_stage, item.worker_id,
                   item.lease_expires_at, item.last_reason_code,
                   item.triage_policy_version,
                   item.triage_reason_codes, item.triage_url,
                   item.triage_protocol, item.triage_content_type,
                   item.triage_content_bytes,
                   item.triage_latest_content_date,
                   item.triage_observed_at, item.first_seen_at, item.depth,
                   item.snapshot_id,
                   reverse(split_part(reverse(item.domain_name), '.', 1))
                       AS zone_name,
                   delegation.active AS delegation_active,
                   delegation.generation,
                   operator_decision.command_type AS operator_decision,
                   CASE
                       WHEN active_dispatch.active THEN 'FORWARDED'
                       WHEN item.skip_recheck_stage IS NULL
                            AND (item.state = ANY(:incoming_states)
                                 OR (item.state = 'RECHECK' AND COALESCE(
                                     item.last_reason_code, ''
                                 ) = ANY(:waiting_reasons))) THEN 'INCOMING'
                       ELSE 'REJECTED'
                   END AS route,
                   EXISTS (
                       SELECT 1 FROM frontier_provenance AS provenance
                       WHERE provenance.frontier_id = item.frontier_id
                         AND provenance.active
                         AND provenance.origin_kind =
                             'ZONE_INGESTION_DOMAIN'
                   ) AS operator_accept_ready,
                   true AS operator_reject_ready
            FROM frontier_item AS item
            JOIN domain_delegation AS delegation
              ON delegation.domain_name = item.domain_name
             AND delegation.active
            LEFT JOIN LATERAL (
                SELECT command.command_type
                FROM frontier_operator_command AS command
                WHERE command.frontier_id = item.frontier_id
                  AND command.command_type IN ('ACCEPT','REJECT')
                ORDER BY command.recorded_at DESC, command.command_id DESC
                LIMIT 1
            ) AS operator_decision ON true
            LEFT JOIN LATERAL (
                SELECT true AS active
                FROM cascade_dispatch AS dispatch
                WHERE dispatch.frontier_id = item.frontier_id
                  AND dispatch.state NOT IN ('CANCEL_PENDING', 'CANCELLED')
                LIMIT 1
            ) AS active_dispatch ON true
            WHERE EXISTS (
                    SELECT 1
                    FROM frontier_provenance AS provenance
                    WHERE provenance.frontier_id = item.frontier_id
                      AND provenance.active
                      AND provenance.origin_kind =
                          'ZONE_INGESTION_DOMAIN'
                  )
              AND (CAST(:state AS text) IS NULL OR item.state = :state)
              AND (
                CAST(:zone_name AS text) IS NULL
                OR reverse(split_part(reverse(item.domain_name), '.', 1))
                    = :zone_name
              )
              AND (
                CAST(:domain_prefix AS text) IS NULL
                OR item.domain_name LIKE :domain_pattern
              )
              AND (
                CAST(:search AS text) IS NULL
                OR lower(item.domain_name) LIKE :search ESCAPE '!'
                OR lower(item.url) LIKE :search ESCAPE '!'
              )
              AND (
                :scope = 'all'
                OR (:scope = 'forwarded' AND active_dispatch.active)
                OR (
                    :scope = 'incoming'
                    AND active_dispatch.active IS NULL
                    AND item.skip_recheck_stage IS NULL
                    AND (item.state = ANY(:incoming_states)
                         OR (item.state = 'RECHECK' AND COALESCE(
                             item.last_reason_code, ''
                         ) = ANY(:waiting_reasons)))
                )
                OR (
                    :scope = 'rejected'
                    AND active_dispatch.active IS NULL
                    AND (
                        item.skip_recheck_stage IS NOT NULL
                        OR NOT (item.state = ANY(:incoming_states)
                            OR (item.state = 'RECHECK' AND COALESCE(
                                item.last_reason_code, ''
                            ) = ANY(:waiting_reasons)))
                    )
                )
              )
            ORDER BY
                CASE WHEN :scope IN ('all', 'incoming')
                    THEN item.priority END DESC,
                CASE WHEN :scope IN ('all', 'incoming')
                    THEN item.first_seen_at END,
                CASE WHEN :scope IN ('forwarded', 'rejected')
                    THEN item.updated_at END DESC,
                item.url
            LIMIT :limit OFFSET :offset
        """)
        with (
            nullcontext(_connection)
            if _connection is not None
            else self._engine.connect() as connection
        ):
            rows = connection.execute(
                query,
                {
                    "state": state,
                    "zone_name": zone_name,
                    "domain_prefix": domain_prefix,
                    "domain_pattern": f"{domain_prefix}%" if domain_prefix else None,
                    "search": search_pattern(search),
                    "scope": scope,
                    "incoming_states": list(_INCOMING_ROUTE_STATES),
                    "waiting_reasons": list(_WAITING_ROUTE_REASONS),
                    "limit": limit,
                    "offset": offset,
                },
            ).mappings()
            return tuple(self._frontier_mapping(row) for row in rows)

    def frontier_items_count(
        self,
        *,
        state: str | None,
        zone_name: str | None,
        domain_prefix: str | None,
        scope: str = "all",
        search: str | None = None,
        _connection: Connection | None = None,
    ) -> int:
        if scope not in {"all", "forwarded", "rejected", "incoming"}:
            raise ValueError("invalid frontier scope")
        query = text("""
            SELECT count(*)
            FROM frontier_item AS item
            WHERE EXISTS (
                    SELECT 1
                    FROM frontier_provenance AS provenance
                    WHERE provenance.frontier_id = item.frontier_id
                      AND provenance.active
                      AND provenance.origin_kind =
                          'ZONE_INGESTION_DOMAIN'
                  )
              AND EXISTS (
                    SELECT 1
                    FROM domain_delegation AS delegation
                    WHERE delegation.domain_name = item.domain_name
                      AND delegation.active
                  )
              AND (CAST(:state AS text) IS NULL OR item.state = :state)
              AND (
                CAST(:zone_name AS text) IS NULL
                OR reverse(split_part(reverse(item.domain_name), '.', 1))
                    = :zone_name
              )
              AND (
                CAST(:domain_prefix AS text) IS NULL
                OR item.domain_name LIKE :domain_pattern
              )
              AND (
                CAST(:search AS text) IS NULL
                OR lower(item.domain_name) LIKE :search ESCAPE '!'
                OR lower(item.url) LIKE :search ESCAPE '!'
              )
              AND (
                :scope = 'all'
                OR (
                    :scope = 'forwarded'
                    AND EXISTS (
                        SELECT 1 FROM cascade_dispatch AS dispatch
                        WHERE dispatch.frontier_id = item.frontier_id
                          AND dispatch.state NOT IN (
                              'CANCEL_PENDING', 'CANCELLED'
                          )
                    )
                )
                OR (
                    :scope = 'incoming'
                    AND item.skip_recheck_stage IS NULL
                    AND (item.state = ANY(:incoming_states)
                         OR (item.state = 'RECHECK' AND COALESCE(
                             item.last_reason_code, ''
                         ) = ANY(:waiting_reasons)))
                    AND NOT EXISTS (
                        SELECT 1 FROM cascade_dispatch AS dispatch
                        WHERE dispatch.frontier_id = item.frontier_id
                          AND dispatch.state NOT IN (
                              'CANCEL_PENDING', 'CANCELLED'
                          )
                    )
                )
                OR (
                    :scope = 'rejected'
                    AND (
                        item.skip_recheck_stage IS NOT NULL
                        OR NOT (item.state = ANY(:incoming_states)
                            OR (item.state = 'RECHECK' AND COALESCE(
                                item.last_reason_code, ''
                            ) = ANY(:waiting_reasons)))
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM cascade_dispatch AS dispatch
                        WHERE dispatch.frontier_id = item.frontier_id
                          AND dispatch.state NOT IN (
                              'CANCEL_PENDING', 'CANCELLED'
                          )
                    )
                )
              )
        """)
        with (
            nullcontext(_connection)
            if _connection is not None
            else self._engine.connect() as connection
        ):
            return int(
                connection.execute(
                    query,
                    {
                        "state": state,
                        "zone_name": zone_name,
                        "domain_prefix": domain_prefix,
                        "domain_pattern": (
                            f"{domain_prefix}%" if domain_prefix else None
                        ),
                        "search": search_pattern(search),
                        "scope": scope,
                        "incoming_states": list(_INCOMING_ROUTE_STATES),
                        "waiting_reasons": list(_WAITING_ROUTE_REASONS),
                    },
                ).scalar_one()
            )

    def frontier_details(self, frontier_id: str) -> dict[str, Any]:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text("""
                    SELECT item.*,
                           reverse(split_part(reverse(item.domain_name), '.', 1))
                               AS zone_name,
                           delegation.active AS delegation_active,
                           delegation.nameservers, delegation.generation,
                           delegation.first_revision_id,
                           delegation.last_revision_id,
                           delegation.last_operation,
                           operator_decision.command_type AS operator_decision,
                           CASE
                               WHEN active_dispatch.active THEN 'FORWARDED'
                               WHEN item.skip_recheck_stage IS NULL
                                    AND (item.state = ANY(:incoming_states)
                                         OR (item.state = 'RECHECK' AND COALESCE(
                                             item.last_reason_code, ''
                                         ) = ANY(:waiting_reasons)))
                                   THEN 'INCOMING'
                               ELSE 'REJECTED'
                           END AS route,
                           EXISTS (
                               SELECT 1 FROM frontier_provenance AS provenance
                               WHERE provenance.frontier_id = item.frontier_id
                                 AND provenance.active
                                 AND provenance.origin_kind =
                                     'ZONE_INGESTION_DOMAIN'
                           ) AS operator_accept_ready,
                           true AS operator_reject_ready
                    FROM frontier_item AS item
                    JOIN domain_delegation AS delegation
                      ON delegation.domain_name = item.domain_name
                     AND delegation.active
                    LEFT JOIN LATERAL (
                        SELECT command.command_type
                        FROM frontier_operator_command AS command
                        WHERE command.frontier_id = item.frontier_id
                          AND command.command_type IN ('ACCEPT','REJECT')
                        ORDER BY command.recorded_at DESC, command.command_id DESC
                        LIMIT 1
                    ) AS operator_decision ON true
                    LEFT JOIN LATERAL (
                        SELECT true AS active
                        FROM cascade_dispatch AS dispatch
                        WHERE dispatch.frontier_id = item.frontier_id
                          AND dispatch.state NOT IN (
                              'CANCEL_PENDING', 'CANCELLED'
                          )
                        LIMIT 1
                    ) AS active_dispatch ON true
                    WHERE item.frontier_id = :frontier_id
                      AND EXISTS (
                          SELECT 1
                          FROM frontier_provenance AS provenance
                          WHERE provenance.frontier_id = item.frontier_id
                            AND provenance.active
                            AND provenance.origin_kind =
                                'ZONE_INGESTION_DOMAIN'
                      )
                """),
                    {
                        "frontier_id": frontier_id,
                        "incoming_states": list(_INCOMING_ROUTE_STATES),
                        "waiting_reasons": list(_WAITING_ROUTE_REASONS),
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(frontier_id)
            provenance = connection.execute(
                text("""
                    SELECT origin_kind, evidence_ref, parent_url, active,
                           recorded_at
                    FROM frontier_provenance
                    WHERE frontier_id = :frontier_id
                    ORDER BY recorded_at, provenance_id
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            policy_decisions = connection.execute(
                text("""
                    SELECT decision.decision_id, decision.feature_set_id,
                           decision.policy_id, decision.version,
                           decision.state,
                           decision.reason_codes, decision.evaluated_at
                    FROM frontier_policy_decision AS decision
                    JOIN frontier_feature_set AS features
                      ON features.feature_set_id = decision.feature_set_id
                    WHERE features.frontier_id = :frontier_id
                    ORDER BY decision.evaluated_at DESC
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            feature_sets = connection.execute(
                text("""
                    SELECT feature_set_id, extractor_version, content_digest,
                           resolved_url, features, observed_at, stored_at
                    FROM frontier_feature_set
                    WHERE frontier_id = :frontier_id
                    ORDER BY observed_at DESC
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            sections = list(
                connection.execute(
                    text("""
                        SELECT section_id, section_url, path_group, state,
                               workflow_state, attempt_count, next_attempt_at,
                               worker_id, lease_expires_at, last_reason_code,
                               last_explored_at, last_snapshot_id,
                               last_feature_set_id, first_observed_at,
                               last_observed_at
                        FROM frontier_section
                        WHERE frontier_id = :frontier_id
                        ORDER BY path_group, section_url
                    """),
                    {"frontier_id": frontier_id},
                ).mappings()
            )
            section_assessments = connection.execute(
                text("""
                    SELECT assessment.assessment_id, assessment.section_id,
                           assessment.feature_set_id, assessment.section_url,
                           assessment.path_group, assessment.state,
                           assessment.text_digest, assessment.languages,
                           assessment.language_confidence_bps,
                           assessment.localization_status,
                           assessment.localization_ref,
                           assessment.literal_subject_matches,
                           assessment.literal_excluded_matches,
                           assessment.duplicate_of, assessment.error_code,
                           assessment.observed_at, assessment.stored_at
                    FROM frontier_section_assessment AS assessment
                    JOIN frontier_section AS section
                      ON section.section_id = assessment.section_id
                    WHERE section.frontier_id = :frontier_id
                    ORDER BY assessment.observed_at DESC,
                             assessment.assessment_id
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            triage = connection.execute(
                text("""
                    SELECT policy_version, observed_at, state,
                           reason_codes, resolved_url, protocol, content_type,
                           content_bytes, content_digest, latest_content_date
                    FROM frontier_triage_result
                    WHERE frontier_id = :frontier_id
                    ORDER BY observed_at DESC
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            redirects = connection.execute(
                text("""
                    SELECT observed_at, hop_index, source_url, target_url,
                           mechanism, status_code
                    FROM frontier_redirect_observation
                    WHERE frontier_id = :frontier_id
                    ORDER BY observed_at DESC, hop_index
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            operator_commands = connection.execute(
                text("""
                    SELECT command_id, actor_id, command_type, reason_code,
                           rationale, scheduled_for, previous_state,
                           previous_next_attempt_at, basis_decision_id,
                           supersedes_command_id, recorded_at
                    FROM frontier_operator_command
                    WHERE frontier_id = :frontier_id
                    ORDER BY recorded_at, command_id
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            snapshots = connection.execute(
                text("""
                    SELECT snapshot_id, source_url, resolved_url, content_type,
                           content_encoding, content_bytes, stored_bytes,
                           content_digest, observed_at, stored_at
                    FROM document_snapshot
                    WHERE frontier_id = :frontier_id
                    ORDER BY observed_at DESC
                """),
                {"frontier_id": frontier_id},
            ).mappings()
            result = self._frontier_mapping(row)
            result["nameservers"] = list(row["nameservers"] or [])
            result["first_revision_id"] = row["first_revision_id"]
            result["last_revision_id"] = row["last_revision_id"]
            result["last_operation"] = row["last_operation"]
            result["provenance"] = [dict(item) for item in provenance]
            result["triage_history"] = [
                {
                    **dict(item),
                    "reason_codes": list(item["reason_codes"]),
                    "reason_explanations": _reason_explanations(item["reason_codes"]),
                }
                for item in triage
            ]
            result["redirect_history"] = [dict(item) for item in redirects]
            result["operator_commands"] = [dict(item) for item in operator_commands]
            result["snapshots"] = [dict(item) for item in snapshots]
            result["feature_sets"] = [dict(item) for item in feature_sets]
            assessments_by_section: dict[str, list[dict[str, Any]]] = {}
            for assessment in section_assessments:
                assessment_mapping = dict(assessment)
                assessment_mapping["languages"] = list(assessment["languages"] or [])
                assessment_mapping["literal_subject_matches"] = list(
                    assessment["literal_subject_matches"] or []
                )
                assessment_mapping["literal_excluded_matches"] = list(
                    assessment["literal_excluded_matches"] or []
                )
                assessments_by_section.setdefault(
                    str(assessment["section_id"]), []
                ).append(assessment_mapping)
            result["sections"] = [
                {
                    **dict(section),
                    "assessment_history": assessments_by_section.get(
                        str(section["section_id"]), []
                    ),
                }
                for section in sections
            ]
            result["policy_decisions"] = [
                {
                    **dict(item),
                    "reason_codes": list(item["reason_codes"]),
                }
                for item in policy_decisions
            ]
            return result

    @measured_stage("triage.claim")
    def claim_frontier(
        self,
        *,
        worker_id: str,
        lease_seconds: int,
        domain_name_scope: str | None = None,
        prefer_discovered: bool = True,
        frontier_id_scope: str | None = None,
        batch_request_id: str | None = None,
    ) -> FrontierLease | None:
        if lease_seconds < 10:
            raise ValueError("frontier lease must be at least 10 seconds")
        with self._engine.begin() as connection:
            # Serialize the paused batch boundary with normal process commands.
            control = connection.execute(
                text(
                    "SELECT desired_state FROM process_control WHERE role='triage' "
                    "FOR UPDATE"
                )
            ).scalar_one()
            if batch_request_id is not None:
                selected = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM frontier_batch WHERE "
                        "request_id=:id "
                        "AND state='RUNNING' AND selected_ids ? :frontier)"
                    ),
                    {"id": batch_request_id, "frontier": frontier_id_scope},
                ).scalar_one()
                if control != "PAUSED" or not selected:
                    raise ValueError("BSS_BATCH_REQUIRES_DRAINED_PAUSE")
            elif connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM frontier_batch WHERE state='RUNNING')"
                )
            ).scalar_one():
                return None
            connection.execute(
                text("""
                    DELETE FROM frontier_worker AS worker
                    WHERE worker.heartbeat_at < now() - interval '24 hours'
                      AND NOT EXISTS (
                          SELECT 1 FROM frontier_item AS item
                          WHERE item.worker_id = worker.worker_id
                            AND item.state IN ('RUNNING', 'EXPLORING')
                            AND item.lease_expires_at >= now()
                      )
                """)
            )
            draining = connection.execute(
                text(
                    "SELECT draining FROM frontier_worker WHERE worker_id = :worker_id"
                ),
                {"worker_id": worker_id},
            ).scalar_one_or_none()
            if draining:
                return None
            predicates = [
                "state = 'DISCOVERED'",
                # Keep the state-dependent clock as one predicate. Independent
                # selectivity estimates for state AND timestamp grossly
                # underestimate this sparse lane and choose a full bitmap sort.
                """state IN ('RETRY_SCHEDULED', 'SKIP', 'RECHECK',
                             'EXPANDED', 'RUNNING') AND CASE
                    WHEN state = 'RUNNING' THEN lease_expires_at < now()
                    ELSE next_attempt_at <= now()
                END""",
            ]
            if not prefer_discovered:
                predicates.reverse()
            if batch_request_id is not None:
                predicates = ["state = 'DISCOVERED'"]
            row = None
            held_zones = list(
                connection.execute(
                    text("""
                SELECT zone_name FROM zone_snapshot_job
                WHERE state NOT IN ('COMPLETE','FAILED_INTEGRITY')
                UNION SELECT zone_name FROM zone_deferred_delta
            """)
                ).scalars()
            )
            zone_predicate = ""
            claim_order = "priority DESC, frontier_id"
            if self.triage_zone_scope:
                # Match the existing zone index, including its tie-breakers.
                # Sorting by the global ID index would scan millions of other
                # zones before finding this sparse scope.
                zone_predicate += """
                    AND reverse(split_part(reverse(domain_name), '.', 1))
                        = :triage_zone_scope
                """
                claim_order = "priority DESC, first_seen_at, url"
                connection.execute(text("SET LOCAL plan_cache_mode=force_custom_plan"))
                if self.triage_zone_scope in held_zones:
                    predicates = []
            if held_zones:
                zone_predicate += """
                    AND NOT EXISTS (SELECT 1 FROM domain_delegation d
                      WHERE d.domain_name=frontier_item.domain_name
                        AND d.zone_name=ANY(:held_zones))
                """
            for predicate in predicates:
                row = (
                    connection.execute(
                        text(f"""
                    WITH candidate AS (
                        SELECT frontier_id, GREATEST(0, EXTRACT(EPOCH FROM (
                            now() - CASE WHEN state = 'RUNNING' THEN lease_expires_at
                            ELSE COALESCE(next_attempt_at, first_seen_at) END
                        )) * 1000) AS queue_age_ms
                        FROM frontier_item
                        WHERE ({predicate})
                        {zone_predicate}
                        {FRONTIER_AUTHORITY}
                        AND (CAST(:frontier_id_scope AS text) IS NULL
                             OR frontier_id=:frontier_id_scope)
                        ORDER BY {claim_order}
                        FOR UPDATE OF frontier_item SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE frontier_item AS item
                    SET state = 'RUNNING', worker_id = :worker_id,
                        lease_expires_at = now() + make_interval(
                            secs => :lease_seconds
                        ),
                        attempt_count = item.attempt_count + 1,
                        next_attempt_at = NULL, updated_at = now()
                    FROM candidate
                    WHERE item.frontier_id = candidate.frontier_id
                    RETURNING item.frontier_id,
                              COALESCE(item.triage_url, item.url) AS url,
                              item.domain_name,
                              item.attempt_count, item.depth, candidate.queue_age_ms,
                              item.skip_recheck_stage
                """),
                        {
                            "worker_id": worker_id,
                            "lease_seconds": lease_seconds,
                            "domain_name_scope": domain_name_scope,
                            "triage_zone_scope": self.triage_zone_scope,
                            "held_zones": held_zones,
                            "frontier_id_scope": frontier_id_scope,
                        },
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is not None:
                    break
            connection.execute(
                text("""
                    INSERT INTO frontier_worker (
                        worker_id, heartbeat_at, current_frontier_id
                    ) VALUES (:worker_id, now(), :frontier_id)
                    ON CONFLICT (worker_id) DO UPDATE SET
                        heartbeat_at = EXCLUDED.heartbeat_at,
                        current_frontier_id = EXCLUDED.current_frontier_id
                """),
                {
                    "worker_id": worker_id,
                    "frontier_id": row["frontier_id"] if row is not None else None,
                },
            )
        if row is None:
            return None
        return FrontierLease(
            frontier_id=str(row["frontier_id"]),
            url=str(row["url"]),
            domain_name=str(row["domain_name"]),
            attempt_count=int(row["attempt_count"]),
            depth=int(row["depth"]),
            triage_reason_codes=tuple(row.get("triage_reason_codes") or ()),
            queue_age_ms=float(row["queue_age_ms"]),
            skip_recheck_stage=row["skip_recheck_stage"],
        )

    @measured_stage("triage.persist")
    def finish_triage(
        self,
        lease: FrontierLease,
        *,
        worker_id: str,
        result: TriageResult,
        recheck_seconds: int | None,
        skip_recheck_stage: str | None = None,
    ) -> None:
        if result.state not in {"SKIP", "RECHECK", "EXPLORE"}:
            raise ValueError("triage result state is invalid")
        localization_waiting = "POLICY_LOCALIZATION_PENDING" in result.reason_codes
        if localization_waiting:
            recheck_seconds = None
        effective_skip_stage = (
            next_skip_recheck_stage(lease.skip_recheck_stage)
            if result.state == "SKIP"
            else None
        )
        if (
            skip_recheck_stage is not None
            and skip_recheck_stage != effective_skip_stage
        ):
            raise ValueError("skip recheck stage does not follow the ladder")
        if effective_skip_stage is not None:
            recheck_seconds = skip_recheck_seconds(effective_skip_stage)
        with self._engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '1500ms'"))
            connection.execute(text("SET LOCAL lock_timeout = '1s'"))
            ready_localizations = []
            if localization_waiting:
                languages = sorted(
                    {
                        canonical_language(language)
                        for field in ("detected_languages", "declared_languages")
                        for language in _string_sequence(
                            result.extracted_features.get(field)
                        )
                    }
                )
                # Lock localization before frontier, matching the event consumer.
                # READY either commits before this read or wakes the saved waiter.
                localizations = connection.execute(
                    text("""
                        SELECT localized.policy_id, localized.version,
                               localized.language, localized.state
                        FROM localized_subject_profile AS localized
                        JOIN exploration_policy AS policy
                          ON policy.policy_id = localized.policy_id
                         AND policy.version = localized.version
                        WHERE policy.pms_policy_ref = :policy_ref
                          AND localized.language = ANY(:languages)
                        ORDER BY localized.language
                        FOR SHARE OF localized
                    """),
                    {
                        "policy_ref": result.policy_version,
                        "languages": languages,
                    },
                ).mappings()
                ready_localizations = [
                    row for row in localizations if row["state"] == "READY"
                ]
            owned = connection.execute(
                text("""
                    SELECT frontier_id FROM frontier_item
                        WHERE frontier_id = :frontier_id
                          AND state = 'RUNNING' AND worker_id = :worker_id
                          AND lease_expires_at >= now()
                          AND EXISTS (
                              SELECT 1
                              FROM frontier_provenance AS provenance
                              WHERE provenance.frontier_id =
                                    frontier_item.frontier_id
                                AND provenance.active
                                AND provenance.origin_kind =
                                    'ZONE_INGESTION_DOMAIN'
                          )
                          AND EXISTS (
                              SELECT 1
                              FROM domain_delegation AS delegation
                              WHERE delegation.domain_name =
                                    frontier_item.domain_name
                                AND delegation.active
                          )
                    FOR NO KEY UPDATE
                """),
                {"frontier_id": lease.frontier_id, "worker_id": worker_id},
            ).scalar_one_or_none()
            if owned is None:
                raise ValueError("frontier lease is not owned by worker")
            values = {
                "frontier_id": lease.frontier_id,
                "worker_id": worker_id,
                "state": result.state,
                "policy_version": result.policy_version,
                "reason_codes": list(result.reason_codes),
                "first_reason": result.reason_codes[0] if result.reason_codes else None,
                "resolved_url": result.resolved_url,
                "protocol": result.protocol,
                "content_type": result.content_type,
                "content_bytes": result.content_bytes,
                "content_digest": result.content_digest,
                "latest_content_date": result.latest_content_date,
                "observed_at": result.observed_at,
                "recheck_seconds": recheck_seconds,
                "skip_recheck_stage": effective_skip_stage,
            }
            extractor_version = str(result.extracted_features["extractor_version"])
            feature_set_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "urn:aelev:crawler-feature-set:"
                    f"{lease.frontier_id}:{extractor_version}:"
                    f"{result.content_digest}:{result.observed_at.isoformat()}",
                )
            )
            connection.execute(
                text("""
                    INSERT INTO frontier_feature_set (
                        feature_set_id, frontier_id, extractor_version,
                        content_digest, resolved_url, features, observed_at
                    ) VALUES (
                        :feature_set_id, :frontier_id, :extractor_version,
                        :content_digest, :resolved_url,
                        CAST(:features AS jsonb), :observed_at
                    )
                    ON CONFLICT (
                        frontier_id, extractor_version, content_digest, observed_at
                    ) DO NOTHING
                """),
                {
                    **values,
                    "feature_set_id": feature_set_id,
                    "extractor_version": extractor_version,
                    "features": json.dumps(
                        result.extracted_features,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                },
            )
            self._persist_frontier_sections(
                connection,
                frontier_id=lease.frontier_id,
                feature_set_id=feature_set_id,
                observed_at=result.observed_at,
                triage_state=result.state,
                documents=result.extracted_features.get("representative_documents", ()),
            )
            projected_policy = (
                connection.execute(
                    text("""
                        SELECT policy_id, version
                        FROM exploration_policy
                        WHERE pms_policy_ref = :policy_ref
                    """),
                    {"policy_ref": result.policy_version},
                )
                .mappings()
                .one_or_none()
            )
            if projected_policy is not None:
                policy_id = str(projected_policy["policy_id"])
                policy_version = int(projected_policy["version"])
            else:
                policy_id, separator, policy_version_text = (
                    result.policy_version.rpartition(":")
                )
                if not separator or not policy_id or not policy_version_text.isdigit():
                    raise ValueError("triage policy reference is invalid")
                policy_version = int(policy_version_text)
            decision_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "urn:aelev:crawler-policy-decision:"
                    f"{feature_set_id}:{result.policy_version}",
                )
            )
            connection.execute(
                text("""
                    INSERT INTO frontier_policy_decision (
                        decision_id, feature_set_id, policy_id, version,
                        state, reason_codes, semantic_evidence
                    ) VALUES (
                        :decision_id, :feature_set_id, :policy_id, :version,
                        :state, :reason_codes, CAST(:semantic_evidence AS jsonb)
                    )
                    ON CONFLICT (feature_set_id, policy_id, version) DO NOTHING
                """),
                {
                    **values,
                    "decision_id": decision_id,
                    "feature_set_id": feature_set_id,
                    "policy_id": policy_id,
                    "version": policy_version,
                    "semantic_evidence": json.dumps(
                        _semantic_evidence(
                            ExtractedFeatures.from_mapping(result.extracted_features)
                        ),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                },
            )
            if result.captured_snapshot is not None:
                snapshot = result.captured_snapshot
                connection.execute(
                    text("""
                    INSERT INTO document_snapshot (
                      snapshot_id,frontier_id,source_url,resolved_url,content_type,
                      content_encoding,content_bytes,stored_bytes,content_digest,
                      payload,observed_at)
                    VALUES (:id,:frontier,:source,:url,:type,'gzip',:size,:stored,
                            :digest,:raw,:observed) ON CONFLICT DO NOTHING
                    """),
                    {
                        "id": snapshot.snapshot_id,
                        "frontier": lease.frontier_id,
                        "source": snapshot.source_url,
                        "url": snapshot.resolved_url,
                        "type": snapshot.content_type,
                        "size": snapshot.content_bytes,
                        "stored": len(snapshot.compressed_payload),
                        "digest": snapshot.content_digest,
                        "raw": snapshot.compressed_payload,
                        "observed": snapshot.observed_at,
                    },
                )
            connection.execute(
                text("""
                    INSERT INTO frontier_triage_result (
                        frontier_id, policy_version, observed_at, state,
                        reason_codes, resolved_url, protocol, content_type,
                        content_bytes, content_digest, latest_content_date
                    ) VALUES (
                        :frontier_id, :policy_version, :observed_at, :state,
                        :reason_codes, :resolved_url, :protocol,
                        :content_type, :content_bytes, :content_digest,
                        :latest_content_date
                    )
                """),
                values,
            )
            for hop_index, redirect in enumerate(result.redirect_chain):
                if redirect.mechanism not in {
                    "HTTP",
                    "HTML_META_REFRESH",
                    "HTML_SCRIPT_ONLOAD",
                }:
                    raise ValueError("redirect mechanism is invalid")
                if redirect.mechanism == "HTTP":
                    if (
                        redirect.status_code is None
                        or not 300 <= redirect.status_code < 400
                    ):
                        raise ValueError("HTTP redirect status is invalid")
                elif redirect.status_code is not None:
                    raise ValueError("client redirect cannot have an HTTP status")
                connection.execute(
                    text("""
                        INSERT INTO frontier_redirect_observation (
                            frontier_id, observed_at, hop_index, source_url,
                            target_url, mechanism, status_code
                        ) VALUES (
                            :frontier_id, :observed_at, :hop_index, :source_url,
                            :target_url, :mechanism, :status_code
                        )
                    """),
                    {
                        "frontier_id": lease.frontier_id,
                        "observed_at": result.observed_at,
                        "hop_index": hop_index,
                        "source_url": redirect.source_url,
                        "target_url": redirect.target_url,
                        "mechanism": redirect.mechanism,
                        "status_code": redirect.status_code,
                    },
                )
            connection.execute(
                text("""
                    UPDATE frontier_item SET
                        state = :state,
                        skip_recheck_stage = :skip_recheck_stage,
                        attempt_count = 0,
                        worker_id = NULL, lease_expires_at = NULL,
                        next_attempt_at = CASE
                            WHEN CAST(:recheck_seconds AS integer) IS NULL THEN NULL
                            ELSE now() + make_interval(
                                secs => CAST(:recheck_seconds AS integer)
                            )
                        END,
                        last_reason_code = :first_reason,
                        triage_policy_version = :policy_version,
                        triage_reason_codes = :reason_codes,
                        triage_url = :resolved_url,
                        triage_protocol = :protocol,
                        triage_content_type = :content_type,
                        triage_content_bytes = :content_bytes,
                        triage_content_digest = :content_digest,
                        triage_latest_content_date = :latest_content_date,
                        triage_observed_at = :observed_at,
                        updated_at = now()
                    WHERE frontier_id = :frontier_id
                      AND state = 'RUNNING' AND worker_id = :worker_id
                """),
                values,
            )
            connection.execute(
                text("""
                    UPDATE frontier_worker SET current_frontier_id = NULL,
                        heartbeat_at = now()
                    WHERE worker_id = :worker_id
                """),
                {"worker_id": worker_id},
            )
            operator_route = (
                connection.execute(
                    text("""
                        SELECT command_id, command_type
                        FROM frontier_operator_command
                        WHERE frontier_id = :frontier_id
                          AND command_type IN ('ACCEPT','REJECT')
                        ORDER BY recorded_at DESC, command_id DESC
                        LIMIT 1
                    """),
                    {"frontier_id": lease.frontier_id},
                )
                .mappings()
                .one_or_none()
            )
            if operator_route is not None:
                from base_screening.handoff_dispatch import (
                    cancel_operator_dispatches,
                    dispatch_operator_accept,
                )

                if operator_route["command_type"] == "ACCEPT":
                    job_id = dispatch_operator_accept(
                        connection,
                        decision_id=decision_id,
                        command_id=str(operator_route["command_id"]),
                        required=False,
                    )
                    connection.execute(
                        text("""
                            UPDATE frontier_item SET
                                state = :state,
                                skip_recheck_stage = NULL,
                                next_attempt_at = CASE
                                    WHEN :schedule_later THEN COALESCE(
                                        next_attempt_at, now() + interval '1 hour'
                                    )
                                    ELSE NULL
                                END,
                                last_reason_code = :reason_code,
                                updated_at = now()
                            WHERE frontier_id = :frontier_id
                        """),
                        {
                            "state": "EXPLORE" if job_id is not None else "RECHECK",
                            "schedule_later": job_id is None
                            and not localization_waiting,
                            "reason_code": (
                                "OPERATOR_ACCEPTED"
                                if job_id is not None
                                else "POLICY_LOCALIZATION_PENDING"
                                if localization_waiting
                                else "OPERATOR_ACCEPT_PENDING_MATERIAL"
                            ),
                            "frontier_id": lease.frontier_id,
                        },
                    )
                else:
                    cancel_operator_dispatches(
                        connection,
                        frontier_id=lease.frontier_id,
                        command_id=str(operator_route["command_id"]),
                    )
                    connection.execute(
                        text("""
                            UPDATE frontier_item SET
                                state = 'SKIP',
                                skip_recheck_stage = :skip_recheck_stage,
                                next_attempt_at = now() + make_interval(
                                    secs => :skip_recheck_seconds
                                ),
                                last_reason_code = 'OPERATOR_REJECTED',
                                updated_at = now()
                            WHERE frontier_id = :frontier_id
                        """),
                        {
                            "frontier_id": lease.frontier_id,
                            "skip_recheck_stage": next_skip_recheck_stage(
                                lease.skip_recheck_stage
                            ),
                            "skip_recheck_seconds": skip_recheck_seconds(
                                next_skip_recheck_stage(lease.skip_recheck_stage)
                            ),
                        },
                    )
            elif result.state == "SKIP" or localization_waiting:
                from base_screening.handoff_dispatch import cancel_dispatches

                cancel_dispatches(
                    connection,
                    frontier_id=lease.frontier_id,
                    causation_id=decision_id,
                )
            elif self.handoff_enabled:
                from base_screening.handoff_dispatch import dispatch_decision

                dispatch_decision(connection, decision_id)
            for localization in ready_localizations:
                self.reschedule_localization_waiters(
                    connection,
                    policy_id=str(localization["policy_id"]),
                    version=int(localization["version"]),
                    language=str(localization["language"]),
                    frontier_id=lease.frontier_id,
                )

    def heartbeat_frontier(
        self,
        lease: FrontierLease,
        *,
        worker_id: str,
        lease_seconds: int,
    ) -> bool:
        if lease_seconds < 10:
            raise ValueError("frontier lease must be at least 10 seconds")
        with self._engine.begin() as connection:
            owned = connection.execute(
                text("""
                    SELECT 1
                    FROM frontier_item
                    WHERE frontier_id = :frontier_id
                      AND state IN ('RUNNING', 'EXPLORING')
                      AND worker_id = :worker_id
                    FOR UPDATE
                """),
                {
                    "frontier_id": lease.frontier_id,
                    "worker_id": worker_id,
                },
            ).scalar_one_or_none()
            if owned is None:
                return False
            if lease.section_id is not None:
                section_owned = connection.execute(
                    text("""
                        SELECT 1
                        FROM frontier_section
                        WHERE section_id = :section_id
                          AND frontier_id = :frontier_id
                          AND workflow_state = 'EXPLORING'
                          AND worker_id = :worker_id
                        FOR UPDATE
                    """),
                    {
                        "section_id": lease.section_id,
                        "frontier_id": lease.frontier_id,
                        "worker_id": worker_id,
                    },
                ).scalar_one_or_none()
                if section_owned is None:
                    return False
                connection.execute(
                    text("""
                        UPDATE frontier_section
                        SET lease_expires_at = now() + make_interval(
                                secs => :lease_seconds
                            )
                        WHERE section_id = :section_id
                    """),
                    {
                        "section_id": lease.section_id,
                        "lease_seconds": lease_seconds,
                    },
                )
            updated = connection.execute(
                text("""
                    UPDATE frontier_item
                    SET lease_expires_at = now() + make_interval(
                            secs => :lease_seconds
                        ),
                        updated_at = now()
                    WHERE frontier_id = :frontier_id
                      AND state IN ('RUNNING', 'EXPLORING')
                      AND worker_id = :worker_id
                """),
                {
                    "frontier_id": lease.frontier_id,
                    "worker_id": worker_id,
                    "lease_seconds": lease_seconds,
                },
            )
            if updated.rowcount != 1:
                return False
            connection.execute(
                text("""
                    UPDATE frontier_worker
                    SET heartbeat_at = now(), current_frontier_id = :frontier_id
                    WHERE worker_id = :worker_id
                """),
                {"frontier_id": lease.frontier_id, "worker_id": worker_id},
            )
        return True

    @staticmethod
    def _persist_frontier_sections(
        connection: Any,
        *,
        frontier_id: str,
        feature_set_id: str,
        observed_at: datetime,
        triage_state: str,
        documents: object,
    ) -> None:
        if not isinstance(documents, Sequence) or isinstance(documents, str | bytes):
            return
        allowed_states = {
            "AMBIGUOUS_CONTEXT",
            "AMBIGUOUS_LANGUAGE",
            "DUPLICATE",
            "FETCH_FAILED",
            "INSUFFICIENT_TEXT",
            "LITERAL_EXCLUSION",
            "LITERAL_SUBJECT_MATCH",
            "LITERAL_SUBJECT_MISMATCH",
            "LOCALIZATION_PENDING",
            "NON_HTML",
        }
        document_values = cast(Sequence[object], documents)
        has_context_decisions = any(
            isinstance(value, Mapping) and "policy_state" in value
            for value in document_values
        )
        has_literal_match = False
        for candidate in document_values:
            if not isinstance(candidate, Mapping):
                continue
            candidate_mapping = cast(Mapping[str, object], candidate)
            if candidate_mapping.get("cascade_status") == "LITERAL_SUBJECT_MATCH":
                has_literal_match = True
                break
        ambiguous_scheduled = False
        for value in document_values:
            if not isinstance(value, Mapping):
                continue
            document = cast(Mapping[str, object], value)
            section_url = document.get("url")
            state = document.get("cascade_status")
            if (
                not isinstance(section_url, str)
                or not section_url
                or not isinstance(state, str)
                or state not in allowed_states
            ):
                continue
            path_group_value = document.get("path_group")
            path_group = path_group_value if isinstance(path_group_value, str) else ""
            section_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"urn:aelev:crawler-section:{frontier_id}:{section_url}",
                )
            )
            assessment_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "urn:aelev:crawler-section-assessment:"
                    f"{section_id}:{feature_set_id}",
                )
            )
            workflow_state = "IGNORED"
            if triage_state == "EXPLORE":
                if has_context_decisions:
                    if document.get("policy_state") == "EXPLORE":
                        workflow_state = "READY"
                elif state == "LITERAL_SUBJECT_MATCH":
                    workflow_state = "READY"
                elif (
                    not has_literal_match
                    and not ambiguous_scheduled
                    and state in {"AMBIGUOUS_CONTEXT", "AMBIGUOUS_LANGUAGE"}
                ):
                    workflow_state = "READY"
                    ambiguous_scheduled = True

            confidence_value = document.get("language_confidence_bps")
            confidence = confidence_value if isinstance(confidence_value, int) else None
            parameters = {
                "section_id": section_id,
                "frontier_id": frontier_id,
                "feature_set_id": feature_set_id,
                "assessment_id": assessment_id,
                "section_url": section_url,
                "path_group": path_group,
                "state": state,
                "workflow_state": workflow_state,
                "text_digest": (
                    document.get("text_digest")
                    if isinstance(document.get("text_digest"), str)
                    else None
                ),
                "languages": _string_sequence(document.get("languages")),
                "language_confidence_bps": confidence,
                "localization_status": (
                    document.get("localization_status")
                    if isinstance(document.get("localization_status"), str)
                    else None
                ),
                "localization_ref": (
                    document.get("localization_ref")
                    if isinstance(document.get("localization_ref"), str)
                    else None
                ),
                "literal_subject_matches": _string_sequence(
                    document.get("literal_subject_matches")
                ),
                "literal_excluded_matches": _string_sequence(
                    document.get("literal_excluded_matches")
                ),
                "duplicate_of": (
                    document.get("duplicate_of")
                    if isinstance(document.get("duplicate_of"), str)
                    else None
                ),
                "error_code": (
                    document.get("error")
                    if isinstance(document.get("error"), str)
                    else None
                ),
                "observed_at": observed_at,
            }
            connection.execute(
                text("""
                    INSERT INTO frontier_section (
                        section_id, frontier_id, section_url, path_group,
                        state, workflow_state, last_feature_set_id,
                        first_observed_at, last_observed_at
                    ) VALUES (
                        :section_id, :frontier_id, :section_url, :path_group,
                        :state, :workflow_state, :feature_set_id,
                        :observed_at, :observed_at
                    )
                    ON CONFLICT (frontier_id, section_url) DO UPDATE SET
                        path_group = EXCLUDED.path_group,
                        state = EXCLUDED.state,
                        workflow_state = CASE
                            WHEN frontier_section.workflow_state = 'EXPLORING'
                            THEN frontier_section.workflow_state
                            ELSE EXCLUDED.workflow_state
                        END,
                        next_attempt_at = CASE
                            WHEN frontier_section.workflow_state = 'EXPLORING'
                            THEN frontier_section.next_attempt_at
                            ELSE NULL
                        END,
                        worker_id = CASE
                            WHEN frontier_section.workflow_state = 'EXPLORING'
                            THEN frontier_section.worker_id
                            ELSE NULL
                        END,
                        lease_expires_at = CASE
                            WHEN frontier_section.workflow_state = 'EXPLORING'
                            THEN frontier_section.lease_expires_at
                            ELSE NULL
                        END,
                        last_reason_code = CASE
                            WHEN frontier_section.workflow_state = 'EXPLORING'
                            THEN frontier_section.last_reason_code
                            ELSE NULL
                        END,
                        last_feature_set_id = EXCLUDED.last_feature_set_id,
                        last_observed_at = EXCLUDED.last_observed_at
                    WHERE EXCLUDED.last_observed_at
                          >= frontier_section.last_observed_at
                """),
                parameters,
            )
            connection.execute(
                text("""
                    INSERT INTO frontier_section_assessment (
                        assessment_id, section_id, feature_set_id,
                        section_url, path_group, state, text_digest,
                        languages, language_confidence_bps,
                        localization_status, localization_ref,
                        literal_subject_matches, literal_excluded_matches,
                        duplicate_of, error_code, observed_at
                    ) VALUES (
                        :assessment_id, :section_id, :feature_set_id,
                        :section_url, :path_group, :state, :text_digest,
                        :languages, :language_confidence_bps,
                        :localization_status, :localization_ref,
                        :literal_subject_matches, :literal_excluded_matches,
                        :duplicate_of, :error_code, :observed_at
                    )
                    ON CONFLICT (section_id, feature_set_id) DO NOTHING
                """),
                parameters,
            )

    def fail_frontier(
        self,
        lease: FrontierLease,
        *,
        worker_id: str,
        state: str,
        reason_code: str,
        retry_seconds: int | None,
        policy_version: str,
        consume_attempt: bool = True,
    ) -> None:
        if state not in {"RETRY_SCHEDULED", "BLOCKED", "EXHAUSTED", "RECHECK"}:
            raise ValueError("frontier failure state is invalid")
        if state == "RECHECK" and (retry_seconds is None or retry_seconds <= 0):
            raise ValueError("technical recheck requires a positive interval")
        with self._engine.begin() as connection:
            updated = connection.execute(
                text("""
                    UPDATE frontier_item SET
                        state = CAST(:state AS varchar), worker_id = NULL,
                        attempt_count = CASE WHEN :state='RECHECK' THEN 0
                            WHEN :consume_attempt THEN attempt_count
                            ELSE GREATEST(0,attempt_count-1) END,
                        lease_expires_at = NULL,
                        next_attempt_at = CASE
                            WHEN CAST(:retry_seconds AS integer) IS NULL THEN NULL
                            ELSE now() + make_interval(
                                secs => CAST(:retry_seconds AS integer)
                            )
                        END,
                        last_reason_code = CASE WHEN :state='RECHECK'
                            THEN 'TECHNICAL_RECHECK_DEFERRED' ELSE :reason_code END,
                        triage_reason_codes = CASE WHEN :state='RECHECK'
                            THEN ARRAY['TECHNICAL_RECHECK_DEFERRED',:reason_code]
                            ELSE triage_reason_codes END,
                        triage_policy_version = :policy_version,
                        updated_at = now()
                    WHERE frontier_id = :frontier_id
                      AND state = 'RUNNING' AND worker_id = :worker_id
                      AND lease_expires_at >= now()
                """),
                {
                    "frontier_id": lease.frontier_id,
                    "worker_id": worker_id,
                    "state": state,
                    "retry_seconds": retry_seconds,
                    "reason_code": reason_code,
                    "policy_version": policy_version,
                    "consume_attempt": consume_attempt,
                },
            )
            if updated.rowcount != 1:
                raise ValueError("frontier lease is not owned by worker")
            connection.execute(
                text("""
                    UPDATE frontier_worker SET current_frontier_id = NULL,
                        heartbeat_at = now()
                    WHERE worker_id = :worker_id
                """),
                {"worker_id": worker_id},
            )

    def defer_exhausted_frontier(
        self,
        *,
        recheck_seconds: int,
        domain_name_scope: str | None = None,
        batch_size: int = 100,
    ) -> int:
        """Move exhausted technical reads back to the durable retry schedule."""
        from base_screening.technical_rechecks import defer_exhausted

        if recheck_seconds <= 0 or not 1 <= batch_size <= 1000:
            raise ValueError("technical recheck repair parameters are invalid")
        with self._engine.begin() as connection:
            return defer_exhausted(
                connection,
                recheck_seconds=recheck_seconds,
                domain_name_scope=domain_name_scope,
                batch_size=batch_size,
            )

    @staticmethod
    def _check_batch_continuity(connection: Any, batch: DeltaBatch) -> None:
        progress = (
            connection.execute(
                text("""
                SELECT revision_digest, previous_revision_id,
                       previous_revision_digest, last_batch_index,
                       final_batch_seen
                FROM zone_revision_progress
                WHERE zone_name = :zone_name AND revision_id = :revision_id
                FOR UPDATE
            """),
                {"zone_name": batch.zone_name, "revision_id": batch.revision_id},
            )
            .mappings()
            .one_or_none()
        )
        if progress is None:
            if batch.batch_index != 0:
                raise InputConflictError("DELTA_BATCH_SEQUENCE_GAP")
            if (batch.previous_revision_id is None) != (
                batch.previous_revision_digest is None
            ):
                raise InputConflictError("REVISION_PREDECESSOR_INCOMPLETE")
            head = (
                connection.execute(
                    text("""
                    SELECT revision_id, revision_digest
                    FROM (
                        SELECT p.revision_id, p.revision_digest,
                               c.recorded_at
                        FROM zone_revision_progress p
                        JOIN zone_revision_clock c USING (revision_id)
                        WHERE p.zone_name = :zone_name
                          AND p.final_batch_seen
                        UNION ALL
                        SELECT revision_id, revision_digest,
                               revision_recorded_at AS recorded_at
                        FROM zone_snapshot_job
                        WHERE zone_name = :zone_name AND state = 'COMPLETE'
                    ) AS completed
                    ORDER BY recorded_at DESC, revision_id DESC
                    LIMIT 1
                """),
                    {"zone_name": batch.zone_name},
                )
                .mappings()
                .one_or_none()
            )
            if head is None:
                if batch.previous_revision_id is not None:
                    raise InputConflictError("REVISION_PREDECESSOR_MISSING")
                return
            if (
                batch.previous_revision_id != head["revision_id"]
                or batch.previous_revision_digest != head["revision_digest"]
            ):
                raise InputConflictError("REVISION_PREDECESSOR_MISMATCH")
            return
        if progress["revision_digest"] != batch.revision_digest:
            raise InputConflictError("REVISION_DIGEST_CONFLICT")
        if (
            progress["previous_revision_id"] != batch.previous_revision_id
            or progress["previous_revision_digest"] != batch.previous_revision_digest
        ):
            raise InputConflictError("REVISION_PREDECESSOR_MISMATCH")
        if progress["final_batch_seen"]:
            raise InputConflictError("DELTA_AFTER_FINAL_BATCH")
        if batch.batch_index != int(progress["last_batch_index"]) + 1:
            raise InputConflictError("DELTA_BATCH_SEQUENCE_GAP")

    @staticmethod
    def _apply_changes(connection: Any, batch: DeltaBatch) -> None:
        grouped: dict[str, list[dict[str, object]]] = {
            key: []
            for key in ("ADDED", "REMOVED", "NAMESERVERS_CHANGED", "REINTRODUCED")
        }
        for change in batch.changes:
            url = f"https://{change.domain_name}/"
            frontier_id = str(uuid.uuid5(uuid.NAMESPACE_URL, url))
            grouped[change.operation].append(
                {
                    "domain_name": change.domain_name,
                    "zone_name": batch.zone_name,
                    "nameservers": list(change.nameservers),
                    "revision_id": batch.revision_id,
                    "operation": change.operation,
                    "url": url,
                    "frontier_id": frontier_id,
                    "provenance_id": str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"urn:aelev:crawler-provenance:{frontier_id}:{batch.delta_batch_id}",
                        )
                    ),
                    "evidence_ref": batch.delta_batch_id,
                }
            )
        active_values = grouped["ADDED"] + grouped["REINTRODUCED"]
        changed_values = grouped["NAMESERVERS_CHANGED"]
        removed_values = grouped["REMOVED"]
        if active_values:
            connection.execute(text(_UPSERT_ACTIVE_DELEGATION), active_values)
            connection.execute(text(_UPSERT_ACTIVE_FRONTIER), active_values)
            connection.execute(text(_INSERT_PROVENANCE), active_values)
        if changed_values:
            connection.execute(text(_UPSERT_ACTIVE_DELEGATION), changed_values)
            connection.execute(text(_RESCHEDULE_CHANGED_FRONTIER), changed_values)
        if removed_values:
            connection.execute(text(_UPSERT_REMOVED_DELEGATION), removed_values)
            connection.execute(text(_DEACTIVATE_PROVENANCE), removed_values)
            connection.execute(text(_SUSPEND_REMOVED_FRONTIER), removed_values)

    @staticmethod
    def _frontier_mapping(row: Any) -> dict[str, Any]:
        reason_codes = list(row["triage_reason_codes"] or [])
        operator_decision = row.get("operator_decision")
        route = str(row.get("route") or "INCOMING")
        state_explanation = _state_explanation(str(row["state"]))
        skip_recheck_stage = row.get("skip_recheck_stage")
        if skip_recheck_stage is not None:
            state_explanation = (
                f"Страница остаётся в отсеве и ожидает этап {skip_recheck_stage}."
            )
        if operator_decision == "ACCEPT":
            state_explanation = "Оператор передал точную страницу следующей стадии."
        elif operator_decision == "REJECT":
            state_explanation = (
                "Оператор вручную отсеял точную страницу; она ожидает этап "
                f"{skip_recheck_stage}."
                if skip_recheck_stage is not None
                else "Оператор вручную отсеял точную страницу."
            )
        return {
            "frontier_id": str(row["frontier_id"]),
            "url": str(row["url"]),
            "domain_name": str(row["domain_name"]),
            "zone_name": row["zone_name"],
            "state": str(row["state"]),
            "state_explanation": state_explanation,
            "route": route,
            "skip_recheck_stage": skip_recheck_stage,
            "route_explanation": _ROUTE_EXPLANATIONS[route],
            "operator_decision": operator_decision,
            "operator_decision_ready": bool(row.get("operator_accept_ready", False)),
            "operator_accept_ready": bool(row.get("operator_accept_ready", False)),
            "operator_reject_ready": bool(row.get("operator_reject_ready", False)),
            "delegation_active": row["delegation_active"],
            "generation": row["generation"],
            "priority": int(row["priority"]),
            "attempt_count": int(row["attempt_count"]),
            "next_attempt_at": row["next_attempt_at"],
            "worker_id": row["worker_id"],
            "lease_expires_at": row["lease_expires_at"],
            "last_reason_code": row["last_reason_code"],
            "last_reason_explanation": _REASON_EXPLANATIONS.get(
                str(row["last_reason_code"]),
                "Причина ещё не описана для оператора.",
            )
            if row["last_reason_code"]
            else None,
            "triage_policy_version": row["triage_policy_version"],
            "triage_reason_codes": reason_codes,
            "triage_reason_explanations": _reason_explanations(reason_codes),
            "triage_url": row["triage_url"],
            "triage_protocol": row["triage_protocol"],
            "triage_content_type": row["triage_content_type"],
            "triage_content_bytes": int(row["triage_content_bytes"] or 0),
            "triage_latest_content_date": row["triage_latest_content_date"],
            "triage_observed_at": row["triage_observed_at"],
            "first_seen_at": row["first_seen_at"],
            "depth": int(row["depth"]),
            "snapshot_id": row["snapshot_id"],
        }

    @staticmethod
    def _json_mapping(row: Any) -> dict[str, Any]:
        return {str(key): value for key, value in row.items()}


_STATE_EXPLANATIONS = {
    "DISCOVERED": "Домен ожидает первой ограниченной проверки.",
    "RUNNING": "Worker сейчас выполняет ограниченную проверку.",
    "RETRY_SCHEDULED": "Временный технический сбой; назначена повторная попытка.",
    "SKIP": "Активная политика отложила исследование до изменения сайта.",
    "RECHECK": "Назначена повторная проверка сайта; причина и срок сохранены.",
    "EXPLORE": "Активная политика направила сайт на полное исследование.",
    "EXPLORING": "Worker сохраняет ограниченный снимок страницы.",
    "EXPLORATION_RETRY": "Исследование прервано временной ошибкой и будет повторено.",
    "EXPANDED": "Снимок страницы сохранён.",
    "BLOCKED": "Обход остановлен постоянным техническим или robots.txt-ограничением.",
    "EXHAUSTED": "Исчерпан бюджет повторов временной ошибки.",
    "DELEGATION_REMOVED": (
        "Прямая доменная делегация удалена; корневой обход остановлен."
    ),
}

_ROUTE_EXPLANATIONS = {
    "INCOMING": "Маршрут ещё не завершён; страница ожидает обработки или повтора.",
    "FORWARDED": "Материал страницы поставлен в передачу следующей стадии.",
    "REJECTED": "Страница не передана следующей стадии.",
}

_REASON_EXPLANATIONS = {
    "TECHNICAL_RECHECK_DEFERRED": (
        "Короткий цикл технических попыток завершён; назначена отложенная "
        "перепроверка. Это не тематический отказ и не задание оператору."
    ),
    "COMMERCIAL_OFFERING": (
        "Обычное коммерческое предложение без подтверждённой нужной роли."
    ),
    "EGRESS_DNS_NOT_FOUND": "Публичная DNS-запись домена не найдена.",
    "EGRESS_LIMIT_INVALID": "Лимиты Base Screening и gateway были несовместимы.",
    "EGRESS_UPSTREAM_FAILED": "Gateway не смог установить соединение с сайтом.",
    "POLICY_LOCALIZATION_PENDING": (
        "Для языка страницы ещё готовится однократная локализация предметного профиля."
    ),
    "POLICY_NEXT_STAGE_PENDING": (
        "Точное несоответствие не доказано; материал передан следующей стадии."
    ),
    "POLICY_REPRESENTATIVE_SAMPLE_PENDING": (
        "Одной страницы недостаточно: ожидается ограниченная выборка "
        "разных разделов сайта."
    ),
    "POLICY_LITERAL_SUBJECT_MISMATCH": (
        "Во всей полной выборке раздела не найдено ни одного "
        "локализованного положительного выражения."
    ),
    "POLICY_LITERAL_EXCLUSION": (
        "Найдено однозначное локализованное исключение без предметного контекста."
    ),
    "TECHNICAL_PARKING_CONFIRMED": (
        "Подтверждена заглушка парковки, продажи или истечения домена; "
        "назначена повторная проверка."
    ),
    "TECHNICAL_HOSTING_PLACEHOLDER_CONFIRMED": (
        "Подтверждена техническая заглушка хостинга вместо содержимого сайта; "
        "назначена повторная проверка."
    ),
    "EGRESS_UPSTREAM_TIMEOUT": "Сайт не ответил в установленный срок.",
    "INSUFFICIENT_IDENTITY_SIGNAL": (
        "Страница не дала достаточных признаков роли организации."
    ),
    "MACHINE_READABLE_LINK": "Главная страница объявляет машиночитаемый источник.",
    "MACHINE_READABLE_ROOT": "Корневой ответ имеет машиночитаемый формат.",
    "POLICY_EXCLUDED_TERM_AMBIGUOUS": (
        "Найден буквальный исключающий сигнал, но его контекст может быть "
        "метафорой; сайт оставлен для смысловой проверки."
    ),
    "OPERATOR_RESCHEDULED": (
        "Оператор назначил повторную ограниченную проверку; основание сохранено "
        "в истории команд."
    ),
    "PROBE_TRUNCATED": "Для оценки использован только ограниченный начальный фрагмент.",
    "PUBLIC_ACCESS_RESTRICTED": "Публичное чтение требует недоступного разрешения.",
    "PUBLIC_DOCUMENT_NOT_FOUND": "Главная страница не существует.",
    "RECENT_CONTENT_DATE": "На странице найдена недавняя дата материала.",
    "REDIRECT_POLICY_REJECTED": (
        "Главная страница перенаправляет запрос; переход ещё не разрешён политикой."
    ),
    "RETRY_BUDGET_EXHAUSTED": (
        "Все разрешённые попытки завершились технической ошибкой."
    ),
    "ROBOTS_DISALLOWED": "robots.txt запрещает автоматическое чтение этой страницы.",
    "ROBOTS_INCOMPLETE": (
        "robots.txt не удалось получить целиком в безопасном пределе; чтение сайта "
        "закрыто, чтобы не пропустить запрет."
    ),
    "REDIRECT_LOCATION_INVALID": (
        "HTTP-перенаправление не содержит безопасного публичного адреса."
    ),
    "CLIENT_REDIRECT_LOCATION_INVALID": (
        "HTML-перенаправление не содержит безопасного публичного адреса."
    ),
    "REDIRECT_LOOP": "Обнаружен цикл перенаправлений страницы.",
    "REDIRECT_LIMIT_EXCEEDED": "Превышен разрешённый предел перенаправлений.",
    "ROBOTS_REDIRECT_REJECTED": (
        "robots.txt перенаправляет запрос; переход запрещён текущей политикой."
    ),
    "ROBOTS_TOO_LARGE": "robots.txt превышает безопасный предел чтения.",
    "STALE_CONTENT_DATE": (
        "На странице найдена давняя дата; сама по себе она не доказывает "
        "бесполезность сайта."
    ),
    "TRANSIENT_FETCH_FAILURE": "Временная сетевая ошибка; проверка будет повторена.",
    "PUBLIC_DOCUMENT_FETCHED": "Неизменяемый снимок страницы сохранён.",
    "PUBLIC_DOCUMENT_TOO_LARGE": "Документ превышает предел полного снимка.",
}

_FRONTIER_RESCHEDULE_REASONS = frozenset(
    {
        "OPERATOR_RECHECK",
        "POLICY_CHANGED",
        "INCIDENT_RECOVERY",
        "TECHNICAL_RECOVERY",
    }
)


def _state_explanation(state: str) -> str:
    return _STATE_EXPLANATIONS.get(state, "Неизвестное состояние frontier.")


def _reason_explanations(reason_codes: list[str] | tuple[str, ...]) -> list[str]:
    return [
        _REASON_EXPLANATIONS.get(code, f"Техническая причина: {code}")
        for code in reason_codes
    ]


_UPSERT_ACTIVE_DELEGATION = """
INSERT INTO domain_delegation (
    domain_name, zone_name, active, nameservers, first_revision_id,
    last_revision_id, last_operation
) VALUES (
    :domain_name, :zone_name, true, :nameservers, :revision_id,
    :revision_id, :operation
)
ON CONFLICT (domain_name) DO UPDATE SET
    zone_name = EXCLUDED.zone_name, active = true,
    nameservers = EXCLUDED.nameservers,
    last_revision_id = EXCLUDED.last_revision_id,
    last_operation = EXCLUDED.last_operation,
    generation = domain_delegation.generation +
        CASE WHEN domain_delegation.active THEN 0 ELSE 1 END,
    updated_at = now()
"""

_UPSERT_REMOVED_DELEGATION = """
INSERT INTO domain_delegation (
    domain_name, zone_name, active, nameservers, first_revision_id,
    last_revision_id, last_operation
) VALUES (
    :domain_name, :zone_name, false, :nameservers, :revision_id,
    :revision_id, :operation
)
ON CONFLICT (domain_name) DO UPDATE SET
    active = false, nameservers = EXCLUDED.nameservers,
    last_revision_id = EXCLUDED.last_revision_id,
    last_operation = EXCLUDED.last_operation, updated_at = now()
"""

_UPSERT_ACTIVE_FRONTIER = """
INSERT INTO frontier_item (frontier_id, url, domain_name, state)
VALUES (:frontier_id, :url, :domain_name, 'DISCOVERED')
ON CONFLICT (url) DO UPDATE SET
    state = CASE
        WHEN frontier_item.state = 'DELEGATION_REMOVED' THEN 'DISCOVERED'
        ELSE frontier_item.state
    END,
    attempt_count = CASE WHEN frontier_item.state='DELEGATION_REMOVED'
        THEN 0 ELSE frontier_item.attempt_count END,
    next_attempt_at = CASE WHEN frontier_item.state='DELEGATION_REMOVED'
        THEN NULL ELSE frontier_item.next_attempt_at END,
    skip_recheck_stage = CASE WHEN frontier_item.state='DELEGATION_REMOVED'
        THEN NULL ELSE frontier_item.skip_recheck_stage END,
    updated_at = now()
"""

_INSERT_PROVENANCE = """
INSERT INTO frontier_provenance (
    provenance_id, frontier_id, origin_kind, evidence_ref, active
) VALUES (
    :provenance_id, :frontier_id, 'ZONE_INGESTION_DOMAIN',
    :evidence_ref, true
)
ON CONFLICT (frontier_id, origin_kind, evidence_ref) DO UPDATE
SET active = true
"""

_RESCHEDULE_CHANGED_FRONTIER = """
UPDATE frontier_item SET
    state = CASE
        WHEN state IN ('SKIP', 'RECHECK', 'RETRY_SCHEDULED', 'EXPLORE',
                      'EXPANDED', 'BLOCKED', 'EXHAUSTED')
        THEN 'DISCOVERED' ELSE state
    END,
    attempt_count = CASE WHEN state IN ('RUNNING','EXPLORING')
        THEN attempt_count ELSE 0 END,
    next_attempt_at = CASE WHEN state IN ('RUNNING','EXPLORING')
        THEN next_attempt_at ELSE NULL END,
    skip_recheck_stage = CASE WHEN state IN ('RUNNING','EXPLORING')
        THEN skip_recheck_stage ELSE NULL END,
    updated_at = now()
WHERE url = :url
"""

_DEACTIVATE_PROVENANCE = """
UPDATE frontier_provenance SET active = false
WHERE frontier_id = :frontier_id
  AND origin_kind = 'ZONE_INGESTION_DOMAIN'
"""

_SUSPEND_REMOVED_FRONTIER = """
UPDATE frontier_item SET state = 'DELEGATION_REMOVED',
    worker_id=NULL,lease_expires_at=NULL,next_attempt_at=NULL,
    skip_recheck_stage=NULL,updated_at = now()
WHERE frontier_id = :frontier_id
"""
