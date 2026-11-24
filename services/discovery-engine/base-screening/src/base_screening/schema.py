from __future__ import annotations

from aelev_delivery.read_projection import projection_tables
from aelev_delivery.schema import count_tables
from aelev_delivery.schema import tables_v1 as delivery_tables
from aelev_runtime.process_control import tables_v1
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from base_screening.zone_snapshot import tables_v1 as snapshot_tables

SCHEMA_HEAD = "20261124_0079"
metadata = MetaData()
tables_v1(metadata)
delivery_tables(metadata)
count_tables(metadata)
snapshot_tables(metadata)
projection_tables(metadata)

frontier_batch = Table(
    "frontier_batch",
    metadata,
    Column("request_id", String(36), primary_key=True),
    Column("seed", String(36), nullable=False),
    Column("actor", String(240), nullable=False),
    Column("rationale", Text, nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("eligible_count", BigInteger, nullable=False),
    Column("selected_ids", JSONB, nullable=False),
    Column("state", String(16), nullable=False),
    Column("result", JSONB),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint(
        "state IN ('RUNNING','COMPLETED','INCOMPLETE')", name="ck_frontier_batch_state"
    ),
    CheckConstraint(
        "jsonb_array_length(selected_ids)<=10", name="ck_frontier_batch_limit"
    ),
)

delivery_cancellation_command = Table(
    "delivery_cancellation_command",
    metadata,
    Column("command_id", String(160), primary_key=True),
    Column("actor_id", String(255), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("request_payload", JSONB, nullable=False),
    Column(
        "delivery_id",
        String(160),
        ForeignKey("delivery_archive.delivery_id"),
        nullable=False,
    ),
    Column(
        "job_id", String(160), ForeignKey("cascade_dispatch.job_id"), nullable=False
    ),
    Column("generation", Integer, nullable=False),
    Column(
        "cancel_event_id",
        String(160),
        ForeignKey("outbox_event.event_id"),
        nullable=False,
    ),
    Column("rationale", Text, nullable=False),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "actor_id",
        "idempotency_key",
        name="uq_delivery_cancellation_command_idempotency",
    ),
    CheckConstraint("generation >= 1", name="ck_delivery_cancellation_generation"),
)


cascade_dispatch = Table(
    "cascade_dispatch",
    metadata,
    Column("job_id", String(160), primary_key=True),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column(
        "decision_id",
        String(160),
        ForeignKey("frontier_policy_decision.decision_id"),
        nullable=False,
    ),
    Column("stage", String(32), nullable=False),
    Column("protocol", String(32), nullable=False, server_default="FILTER_ONLY_V3"),
    Column("generation", Integer, nullable=False),
    Column("state", String(32), nullable=False, server_default="PENDING"),
    Column("context", JSONB, nullable=False),
    Column("result", JSONB),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("completed_at", DateTime(timezone=True)),
)
Index(
    "ix_cascade_dispatch_decision_state",
    cascade_dispatch.c.decision_id,
    cascade_dispatch.c.state,
)
Index(
    "ix_cascade_dispatch_progress",
    cascade_dispatch.c.decision_id,
    cascade_dispatch.c.state,
    postgresql_include=["frontier_id", "stage", "protocol"],
)
Index(
    "ix_cascade_dispatch_frontier_state",
    cascade_dispatch.c.frontier_id,
    cascade_dispatch.c.state,
)
Index(
    "uq_cascade_dispatch_active_frontier",
    cascade_dispatch.c.frontier_id,
    unique=True,
    postgresql_where=text("state NOT IN ('CANCEL_PENDING','CANCELLED')"),
)

inbox_event = Table(
    "inbox_event",
    metadata,
    Column("inbox_id", String(71), primary_key=True),
    Column("event_id", String(160), nullable=False),
    Column("event_source", String(512), nullable=False),
    Column("event_digest", String(71), nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("kafka_topic", String(255), nullable=False),
    Column("kafka_partition", Integer, nullable=False),
    Column("kafka_offset", BigInteger, nullable=False),
    Column(
        "accepted_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint("event_source", "event_id", name="uq_inbox_source_event"),
)
Index(
    "uq_inbox_coordinate",
    inbox_event.c.kafka_topic,
    inbox_event.c.kafka_partition,
    inbox_event.c.kafka_offset,
    unique=True,
    postgresql_where=text("kafka_partition >= 0"),
)

quarantined_event = Table(
    "quarantined_event",
    metadata,
    Column("kafka_topic", String(255), primary_key=True),
    Column("kafka_partition", Integer, primary_key=True),
    Column("kafka_offset", BigInteger, primary_key=True),
    Column("payload_digest", String(71), nullable=False),
    Column("error_code", String(128), nullable=False),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
    Column("resolution_code", String(128), nullable=True),
)

delta_batch = Table(
    "delta_batch",
    metadata,
    Column("delta_batch_id", String(200), primary_key=True),
    Column("inbox_id", String(71), ForeignKey("inbox_event.inbox_id"), nullable=False),
    Column("zone_name", String(253), nullable=False),
    Column("revision_id", String(160), nullable=False),
    Column("revision_digest", String(71), nullable=False),
    Column("batch_index", Integer, nullable=False),
    Column("is_last_batch", Boolean, nullable=False),
    Column("change_count", Integer, nullable=False),
    Column(
        "applied_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    UniqueConstraint(
        "zone_name", "revision_id", "batch_index", name="uq_delta_revision_batch"
    ),
)

zone_revision_progress = Table(
    "zone_revision_progress",
    metadata,
    Column("zone_name", String(253), primary_key=True),
    Column("revision_id", String(160), primary_key=True),
    Column("revision_digest", String(71), nullable=False),
    Column("previous_revision_id", String(160)),
    Column("previous_revision_digest", String(71)),
    Column("last_batch_index", Integer, nullable=False),
    Column("final_batch_seen", Boolean, nullable=False, server_default="false"),
    Column("received_batches", Integer, nullable=False, server_default="0"),
    Column("received_changes", BigInteger, nullable=False, server_default="0"),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)

domain_delegation = Table(
    "domain_delegation",
    metadata,
    Column("domain_name", String(253), primary_key=True),
    Column("zone_name", String(253), nullable=False),
    Column("active", Boolean, nullable=False),
    Column("nameservers", ARRAY(Text), nullable=False),
    Column("first_revision_id", String(160), nullable=False),
    Column("last_revision_id", String(160), nullable=False),
    Column("last_operation", String(32), nullable=False),
    Column("generation", Integer, nullable=False, server_default="1"),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
domain_delegation_lifecycle = Table(
    "domain_delegation_lifecycle",
    metadata,
    Column("domain_name", String(253), primary_key=True),
    Column("zone_name", String(253), nullable=False),
    Column("delegation_generation", BigInteger, nullable=False),
    Column("state", String(16), nullable=False),
    Column("zone_revision_id", String(160), nullable=False),
    Column("event_id", String(160), nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
Index(
    "ix_domain_delegation_zone_active",
    domain_delegation.c.zone_name,
    domain_delegation.c.active,
)

crawler_zone_domain_stat = Table(
    "crawler_zone_domain_stat",
    metadata,
    Column("zone_name", String(253), primary_key=True),
    Column("total_delegations", BigInteger, nullable=False, server_default="0"),
    Column("active_delegations", BigInteger, nullable=False, server_default="0"),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

frontier_item = Table(
    "frontier_item",
    metadata,
    Column("frontier_id", String(160), primary_key=True),
    Column("url", Text, nullable=False, unique=True),
    Column("domain_name", String(253), nullable=False),
    Column("state", String(32), nullable=False),
    Column("priority", Integer, nullable=False, server_default="100"),
    Column("attempt_count", Integer, nullable=False, server_default="0"),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("skip_recheck_stage", String(16)),
    Column("worker_id", String(255)),
    Column("lease_expires_at", DateTime(timezone=True)),
    Column("last_reason_code", String(128)),
    Column("triage_policy_version", String(128)),
    Column("triage_reason_codes", ARRAY(Text), nullable=False, server_default="{}"),
    Column("triage_url", Text),
    Column("triage_protocol", String(16)),
    Column("triage_content_type", String(255)),
    Column("triage_content_bytes", Integer, nullable=False, server_default="0"),
    Column("triage_content_digest", String(71)),
    Column("triage_latest_content_date", String(32)),
    Column("triage_observed_at", DateTime(timezone=True)),
    Column("processing_completed_at", DateTime(timezone=True)),
    Column("depth", Integer, nullable=False, server_default="0"),
    Column("snapshot_id", String(160)),
    Column(
        "first_seen_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
CheckConstraint(
    "skip_recheck_stage IS NULL OR skip_recheck_stage IN "
    "('RECHECK10','RECHECK30','RECHECK100','RECHECK300','RECHECK1000')",
    name="ck_frontier_skip_recheck_stage",
    table=frontier_item,
)
Index(
    "ix_frontier_claim",
    frontier_item.c.state,
    frontier_item.c.next_attempt_at,
    frontier_item.c.priority,
)
Index(
    "ix_frontier_skip_recheck",
    frontier_item.c.skip_recheck_stage,
    frontier_item.c.next_attempt_at,
    frontier_item.c.priority.desc(),
    frontier_item.c.frontier_id,
    postgresql_where=text("skip_recheck_stage IS NOT NULL"),
)
Index(
    "ix_frontier_zone_listing",
    text("reverse(split_part(reverse(domain_name), '.', 1))"),
    frontier_item.c.priority.desc(),
    frontier_item.c.first_seen_at,
    frontier_item.c.url,
)
Index(
    "ix_frontier_discovered_claim",
    frontier_item.c.priority.desc(),
    frontier_item.c.frontier_id,
    postgresql_where=text("state = 'DISCOVERED'"),
)
Index(
    "ix_frontier_revisit_claim",
    frontier_item.c.priority.desc(),
    frontier_item.c.frontier_id,
    postgresql_where=text(
        "state IN ('RETRY_SCHEDULED', 'SKIP', 'RECHECK', 'EXPANDED', 'RUNNING')"
    ),
)
Index(
    "ix_frontier_listing",
    frontier_item.c.priority.desc(),
    frontier_item.c.first_seen_at,
    frontier_item.c.url,
)
Index(
    "ix_frontier_incoming_age",
    frontier_item.c.first_seen_at,
    frontier_item.c.frontier_id.collate("C"),
    postgresql_where=text(
        "triage_observed_at IS NULL AND "
        "state IN ('DISCOVERED', 'RETRY_SCHEDULED', 'RUNNING', 'RECHECK')"
    ),
)
Index(
    "ix_frontier_rejected_recent",
    frontier_item.c.triage_observed_at.desc(),
    frontier_item.c.frontier_id.collate("C").desc(),
    postgresql_where=text("state = 'SKIP' AND triage_observed_at IS NOT NULL"),
)
Index(
    "ix_frontier_state_listing",
    frontier_item.c.state,
    frontier_item.c.priority.desc(),
    frontier_item.c.first_seen_at,
    frontier_item.c.url,
)
Index(
    "ix_frontier_domain_claim",
    frontier_item.c.domain_name,
    frontier_item.c.priority.desc(),
    frontier_item.c.frontier_id,
)
Index(
    "ix_frontier_technical_recheck",
    frontier_item.c.state,
    frontier_item.c.frontier_id.collate("C"),
    postgresql_include=["next_attempt_at", "last_reason_code", "domain_name"],
    postgresql_where=text(
        "state='EXHAUSTED' OR "
        "(state='RECHECK' AND last_reason_code='TECHNICAL_RECHECK_DEFERRED')"
    ),
)

crawler_technical_recheck_schedule = Table(
    "crawler_technical_recheck_schedule",
    metadata,
    Column(
        "frontier_id",
        String(160, collation="C"),
        ForeignKey("frontier_item.frontier_id"),
        primary_key=True,
    ),
    Column("domain_name", String(253), nullable=False),
    Column("next_attempt_at", DateTime(timezone=True)),
)


crawler_object_count_delta = Table(
    "crawler_object_count_delta",
    metadata,
    Column("backend_pid", Integer, primary_key=True),
    Column("metric", String(64), primary_key=True),
    Column("item_delta", BigInteger, nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)

crawler_frontier_state_stat = Table(
    "crawler_frontier_state_stat",
    metadata,
    Column("state", String(32), primary_key=True),
    Column("item_count", BigInteger, nullable=False, server_default="0"),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

crawler_frontier_state_delta = Table(
    "crawler_frontier_state_delta",
    metadata,
    Column("backend_pid", Integer, primary_key=True),
    Column("state", String(32), primary_key=True),
    Column("item_delta", BigInteger, nullable=False),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

crawler_triaged_domain = Table(
    "crawler_triaged_domain",
    metadata,
    Column("frontier_id", String(160), primary_key=True),
    Column("first_completed_at", DateTime(timezone=True), nullable=False),
    Column("last_completed_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_crawler_triaged_domain_first_completed",
    crawler_triaged_domain.c.first_completed_at,
)

crawler_triage_completion_stat = Table(
    "crawler_triage_completion_stat",
    metadata,
    Column("stat_key", String(32), primary_key=True),
    Column("completed_domains", BigInteger, nullable=False, server_default="0"),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

frontier_provenance = Table(
    "frontier_provenance",
    metadata,
    Column("provenance_id", String(160), primary_key=True),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column("origin_kind", String(32), nullable=False),
    Column("evidence_ref", String(200), nullable=False),
    Column("parent_url", Text),
    Column("active", Boolean, nullable=False, server_default="true"),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "frontier_id", "origin_kind", "evidence_ref", name="uq_frontier_provenance"
    ),
)

frontier_triage_result = Table(
    "frontier_triage_result",
    metadata,
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        primary_key=True,
    ),
    Column("policy_version", String(128), primary_key=True),
    Column("observed_at", DateTime(timezone=True), primary_key=True),
    Column("state", String(32), nullable=False),
    Column("reason_codes", ARRAY(Text), nullable=False),
    Column("resolved_url", Text, nullable=False),
    Column("protocol", String(16), nullable=False),
    Column("content_type", String(255), nullable=False),
    Column("content_bytes", Integer, nullable=False),
    Column("content_digest", String(71), nullable=False),
    Column("latest_content_date", String(32)),
)
Index("ix_frontier_triage_observed", frontier_triage_result.c.observed_at)
Index(
    "ix_frontier_triage_progress",
    frontier_triage_result.c.frontier_id,
    frontier_triage_result.c.policy_version,
    frontier_triage_result.c.observed_at,
    postgresql_include=["state", "content_digest"],
)

frontier_redirect_observation = Table(
    "frontier_redirect_observation",
    metadata,
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        primary_key=True,
    ),
    Column("observed_at", DateTime(timezone=True), primary_key=True),
    Column("hop_index", Integer, primary_key=True),
    Column("source_url", Text, nullable=False),
    Column("target_url", Text, nullable=False),
    Column("mechanism", String(32), nullable=False),
    Column("status_code", Integer),
)
Index(
    "ix_frontier_redirect_observed",
    frontier_redirect_observation.c.observed_at,
)

exploration_policy = Table(
    "exploration_policy",
    metadata,
    Column("policy_id", String(128), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("state", String(32), nullable=False),
    Column("definition", JSONB, nullable=False),
    Column("definition_digest", String(71), nullable=False),
    Column("pms_policy_ref", String(71), unique=True),
    Column("created_by", String(255), nullable=False),
    Column("activated_by", String(255)),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("validated_at", DateTime(timezone=True)),
    Column("activated_at", DateTime(timezone=True)),
    UniqueConstraint("definition_digest", name="uq_exploration_policy_digest"),
)
Index(
    "uq_exploration_policy_active",
    exploration_policy.c.state,
    unique=True,
    postgresql_where=exploration_policy.c.state == "ACTIVE",
)

policy_projection_inbox = Table(
    "policy_projection_inbox",
    metadata,
    Column("event_source", String(512), primary_key=True),
    Column("event_id", String(160), primary_key=True),
    Column("payload_digest", String(71), nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("topic", String(255), nullable=False),
    Column("kafka_partition", Integer, nullable=False),
    Column("kafka_offset", BigInteger, nullable=False),
    Column(
        "received_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "topic",
        "kafka_partition",
        "kafka_offset",
        name="uq_policy_projection_coordinate",
    ),
)

policy_snapshot_projection = Table(
    "policy_snapshot_projection",
    metadata,
    Column("policy_ref", String(71), primary_key=True),
    Column("content_schema", String(500), nullable=False),
    Column("source_language", String(35), nullable=False),
    Column("definition", JSONB, nullable=False),
    Column("line_paths", JSONB, nullable=False),
    Column("lines", JSONB, nullable=False),
    Column("publication_id", String(160), nullable=False),
    Column("activated_at", DateTime(timezone=True), nullable=False),
    Column("state", String(24), nullable=False),
    Column("event_digest", String(71), nullable=False),
    CheckConstraint("state IN ('ACTIVE','RETIRED')", name="ck_policy_snapshot_state"),
)
Index(
    "uq_policy_snapshot_active",
    policy_snapshot_projection.c.state,
    unique=True,
    postgresql_where=policy_snapshot_projection.c.state == "ACTIVE",
)

policy_localization_projection = Table(
    "policy_localization_projection",
    metadata,
    Column(
        "policy_ref",
        String(71),
        ForeignKey("policy_snapshot_projection.policy_ref"),
        primary_key=True,
    ),
    Column("target_language", String(35), primary_key=True),
    Column("state", String(24), nullable=False),
    Column("line_paths", JSONB, nullable=False),
    Column("lines", JSONB, nullable=False),
    Column("localization_ref", String(71), nullable=False),
    Column("error_code", String(128), nullable=False),
    Column("event_digest", String(71), nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    CheckConstraint(
        "state IN ('READY','FAILED')", name="ck_policy_localization_projection"
    ),
)


exploration_policy_application = Table(
    "exploration_policy_application",
    metadata,
    Column("application_id", String(160), primary_key=True),
    Column("policy_id", String(128), nullable=False),
    Column("version", Integer, nullable=False),
    Column("state", String(32), nullable=False),
    Column("last_frontier_id", String(160)),
    Column("processed_count", BigInteger, nullable=False, server_default="0"),
    Column("changed_count", BigInteger, nullable=False, server_default="0"),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("completed_at", DateTime(timezone=True)),
    ForeignKeyConstraint(
        ["policy_id", "version"],
        ["exploration_policy.policy_id", "exploration_policy.version"],
    ),
)

frontier_feature_set = Table(
    "frontier_feature_set",
    metadata,
    Column("feature_set_id", String(160), primary_key=True),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column("extractor_version", String(128), nullable=False),
    Column("content_digest", String(71), nullable=False),
    Column("resolved_url", Text, nullable=False),
    Column("features", JSONB, nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column(
        "stored_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    UniqueConstraint(
        "frontier_id",
        "extractor_version",
        "content_digest",
        "observed_at",
        name="uq_frontier_feature_observation",
    ),
)
Index("ix_frontier_feature_observed", frontier_feature_set.c.observed_at)
Index(
    "ix_frontier_feature_progress",
    frontier_feature_set.c.frontier_id,
    frontier_feature_set.c.observed_at,
    postgresql_include=["feature_set_id", "content_digest"],
)
Index(
    "ix_frontier_feature_filter_stage",
    frontier_feature_set.c.features["filter_stage"].astext,
)

frontier_section = Table(
    "frontier_section",
    metadata,
    Column("section_id", String(160), primary_key=True),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column("section_url", Text, nullable=False),
    Column("path_group", Text, nullable=False),
    Column("state", String(64), nullable=False),
    Column(
        "workflow_state",
        String(64),
        nullable=False,
        server_default="IGNORED",
    ),
    Column("attempt_count", Integer, nullable=False, server_default="0"),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("worker_id", String(160)),
    Column("lease_expires_at", DateTime(timezone=True)),
    Column("last_reason_code", String(160)),
    Column("last_explored_at", DateTime(timezone=True)),
    Column(
        "last_snapshot_id",
        String(160),
        ForeignKey("document_snapshot.snapshot_id"),
    ),
    Column(
        "last_feature_set_id",
        String(160),
        ForeignKey("frontier_feature_set.feature_set_id"),
        nullable=False,
    ),
    Column("first_observed_at", DateTime(timezone=True), nullable=False),
    Column("last_observed_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "frontier_id",
        "section_url",
        name="uq_frontier_section_url",
    ),
    Index("ix_frontier_section_state", "state", "last_observed_at"),
    Index(
        "ix_frontier_section_workflow",
        "workflow_state",
        "next_attempt_at",
        "last_observed_at",
    ),
)

frontier_section_assessment = Table(
    "frontier_section_assessment",
    metadata,
    Column("assessment_id", String(160), primary_key=True),
    Column(
        "section_id",
        String(160),
        ForeignKey("frontier_section.section_id"),
        nullable=False,
    ),
    Column(
        "feature_set_id",
        String(160),
        ForeignKey("frontier_feature_set.feature_set_id"),
        nullable=False,
    ),
    Column("section_url", Text, nullable=False),
    Column("path_group", Text, nullable=False),
    Column("state", String(64), nullable=False),
    Column("text_digest", String(71)),
    Column("languages", ARRAY(Text), nullable=False, server_default="{}"),
    Column("language_confidence_bps", Integer),
    Column("localization_status", String(64)),
    Column("localization_ref", String(160)),
    Column("literal_subject_matches", ARRAY(Text), nullable=False, server_default="{}"),
    Column(
        "literal_excluded_matches", ARRAY(Text), nullable=False, server_default="{}"
    ),
    Column("duplicate_of", Text),
    Column("error_code", String(128)),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column(
        "stored_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    UniqueConstraint(
        "section_id",
        "feature_set_id",
        name="uq_section_feature_assessment",
    ),
    Index(
        "ix_frontier_section_assessment_observed",
        "section_id",
        "observed_at",
    ),
)

frontier_policy_decision = Table(
    "frontier_policy_decision",
    metadata,
    Column("decision_id", String(160), primary_key=True),
    Column(
        "feature_set_id",
        String(160),
        ForeignKey("frontier_feature_set.feature_set_id"),
        nullable=False,
    ),
    Column("policy_id", String(128), nullable=False),
    Column("version", Integer, nullable=False),
    Column("state", String(32), nullable=False),
    Column("reason_codes", ARRAY(Text), nullable=False),
    Column("semantic_evidence", JSONB, nullable=False, server_default="{}"),
    Column(
        "evaluated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    ForeignKeyConstraint(
        ["policy_id", "version"],
        ["exploration_policy.policy_id", "exploration_policy.version"],
    ),
    UniqueConstraint(
        "feature_set_id",
        "policy_id",
        "version",
        name="uq_feature_exploration_policy_decision",
    ),
)

Index(
    "ix_frontier_policy_progress",
    frontier_policy_decision.c.feature_set_id,
    frontier_policy_decision.c.policy_id,
    frontier_policy_decision.c.version,
    postgresql_include=["decision_id", "evaluated_at"],
)


def _localized_profile_table(name: str) -> Table:
    return Table(
        name,
        metadata,
        Column("policy_id", String(128), primary_key=True),
        Column("version", Integer, primary_key=True),
        Column("language", String(35), primary_key=True),
        Column("state", String(32), nullable=False),
        Column("source_profile_ref", String(71), nullable=False),
        Column("translator_ref", String(256)),
        Column("localized_profile", JSONB),
        Column("localization_ref", String(71)),
        Column("request_payload", JSONB),
        Column("response_payload", JSONB),
        Column("error_code", String(128)),
        Column("attempt_count", Integer, nullable=False, server_default="0"),
        Column("next_attempt_at", DateTime(timezone=True), nullable=False),
        Column("worker_id", String(255)),
        Column("lease_expires_at", DateTime(timezone=True)),
        Column(
            "created_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        ForeignKeyConstraint(
            ["policy_id", "version"],
            ["exploration_policy.policy_id", "exploration_policy.version"],
        ),
        CheckConstraint(
            "state IN ('PENDING', 'RUNNING', 'READY', 'RETRY_SCHEDULED', 'FAILED')",
            name=f"ck_{name}_state",
        ),
        Index(f"ix_{name}_queue", "state", "next_attempt_at"),
    )


localized_subject_profile = _localized_profile_table("localized_subject_profile")

frontier_worker = Table(
    "frontier_worker",
    metadata,
    Column("worker_id", String(255), primary_key=True),
    Column("heartbeat_at", DateTime(timezone=True), nullable=False),
    Column("current_frontier_id", String(160)),
    Column("draining", Boolean, nullable=False, server_default="false"),
    Index("ix_frontier_worker_heartbeat", "heartbeat_at"),
)

document_snapshot = Table(
    "document_snapshot",
    metadata,
    Column("snapshot_id", String(160), primary_key=True),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column("source_url", Text, nullable=False),
    Column("resolved_url", Text, nullable=False),
    Column("content_type", String(255), nullable=False),
    Column("content_encoding", String(32), nullable=False),
    Column("content_bytes", Integer, nullable=False),
    Column("stored_bytes", Integer, nullable=False),
    Column("content_digest", String(71), nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column(
        "stored_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    UniqueConstraint(
        "frontier_id", "content_digest", name="uq_snapshot_frontier_digest"
    ),
)

frontier_operator_command = Table(
    "frontier_operator_command",
    metadata,
    Column("command_id", String(160), primary_key=True),
    Column("actor_id", String(255), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("request_payload", JSONB, nullable=False),
    Column(
        "frontier_id",
        String(160),
        ForeignKey("frontier_item.frontier_id"),
        nullable=False,
    ),
    Column("command_type", String(32), nullable=False),
    Column("reason_code", String(64), nullable=False),
    Column("rationale", Text, nullable=False),
    Column("scheduled_for", DateTime(timezone=True), nullable=False),
    Column("previous_state", String(32), nullable=False),
    Column("previous_next_attempt_at", DateTime(timezone=True)),
    Column(
        "basis_decision_id",
        String(160),
        ForeignKey(
            "frontier_policy_decision.decision_id",
            name="fk_frontier_operator_command_basis_decision",
        ),
    ),
    Column(
        "supersedes_command_id",
        String(160),
        ForeignKey(
            "frontier_operator_command.command_id",
            name="fk_frontier_operator_command_supersedes",
        ),
    ),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "actor_id",
        "idempotency_key",
        name="uq_frontier_operator_command_idempotency",
    ),
    CheckConstraint(
        "command_type IN ('RESCHEDULE','ACCEPT','REJECT')",
        name="ck_frontier_operator_command_type",
    ),
    CheckConstraint(
        "reason_code IN ('OPERATOR_RECHECK', 'POLICY_CHANGED', "
        "'INCIDENT_RECOVERY', 'TECHNICAL_RECOVERY', "
        "'OPERATOR_ACCEPT', 'OPERATOR_REJECT')",
        name="ck_frontier_operator_command_reason",
    ),
)
Index(
    "ix_frontier_operator_decision_latest",
    frontier_operator_command.c.frontier_id,
    frontier_operator_command.c.recorded_at.desc(),
    frontier_operator_command.c.command_id.desc(),
    postgresql_where=frontier_operator_command.c.command_type.in_(("ACCEPT", "REJECT")),
)

outbox_event = Table(
    "outbox_event",
    metadata,
    Column("event_id", String(160), primary_key=True),
    Column("event_type", String(255), nullable=False),
    Column("topic", String(255), nullable=False),
    Column("partition_key", String(255), nullable=False),
    Column("payload_digest", String(71), nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("state", String(16), nullable=False, server_default="PENDING"),
    Column("attempt_count", Integer, nullable=False, server_default="0"),
    Column("last_error_code", String(128)),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("published_at", DateTime(timezone=True)),
)
Index("ix_outbox_pending", outbox_event.c.state, outbox_event.c.created_at)

outbox_stage_request = Table(
    "outbox_stage_request",
    metadata,
    Column(
        "event_id",
        String(160),
        ForeignKey("outbox_event.event_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("job_id", Text, nullable=False, index=True),
)
