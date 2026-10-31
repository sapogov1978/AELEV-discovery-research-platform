"""SQLAlchemy metadata for the Zone Ingestion canonical store."""

from __future__ import annotations

from aelev_delivery.read_projection import projection_tables
from aelev_delivery.schema import count_tables
from aelev_delivery.schema import tables_v1 as delivery_tables
from aelev_runtime.process_control import tables_v1
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    false,
    func,
)

from zone_ingestion.snapshot_export import tables_v1 as snapshot_tables

metadata = MetaData()
tables_v1(metadata)
delivery_tables(metadata)
count_tables(metadata)
projection_tables(metadata)
snapshot_tables(metadata)

zone_catalog = Table(
    "zone_catalog",
    metadata,
    Column("zone_name", String(253), primary_key=True),
    Column("delegated", Boolean, nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=false()),
    Column("iana_revision", String(32), nullable=False),
    Column("zone_type", String(128)),
    Column("manager_name", Text),
    Column("delegation_url", Text),
    Column("catalog_refreshed_at", DateTime(timezone=True), nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)

tld_catalog_snapshot = Table(
    "tld_catalog_snapshot",
    metadata,
    Column("snapshot_id", String(160), primary_key=True),
    Column("iana_revision", String(32), nullable=False, unique=True),
    Column("content_digest", String(71), nullable=False, unique=True),
    Column("entry_count", Integer, nullable=False),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint("entry_count > 0", name="ck_tld_catalog_entry_count"),
)

zone_access_grant = Table(
    "zone_access_grant",
    metadata,
    Column("grant_id", String(160), primary_key=True),
    Column(
        "zone_name", String(253), ForeignKey("zone_catalog.zone_name"), nullable=False
    ),
    Column("provider", String(32), nullable=False),
    Column("valid_from", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("minimum_interval_seconds", Integer, nullable=False),
    Column("state", String(32), nullable=False),
    Column("last_verified_at", DateTime(timezone=True)),
    Column("last_verification_status", String(32)),
    Column("provider_request_id", String(160)),
    Column("provider_status", String(64)),
    Column("provider_auto_renew", Boolean),
    Column("provider_checked_at", DateTime(timezone=True)),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    CheckConstraint("minimum_interval_seconds >= 86400", name="ck_grant_min_interval"),
    CheckConstraint("expires_at > valid_from", name="ck_grant_time_range"),
    UniqueConstraint("zone_name", "provider", name="uq_zone_grant_provider"),
    UniqueConstraint(
        "provider", "provider_request_id", name="uq_zone_grant_provider_request"
    ),
)

czds_zone_availability = Table(
    "czds_zone_availability",
    metadata,
    Column(
        "zone_name", String(253), ForeignKey("zone_catalog.zone_name"), primary_key=True
    ),
    Column("download_url", Text, nullable=False),
    Column("available", Boolean, nullable=False),
    Column("first_seen_at", DateTime(timezone=True), nullable=False),
    Column("last_checked_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
Index("ix_czds_zone_availability_checked", czds_zone_availability.c.last_checked_at)

zone_sync_run = Table(
    "zone_sync_run",
    metadata,
    Column("run_id", String(160), primary_key=True),
    Column("operation", String(32), nullable=False),
    Column("state", String(16), nullable=False),
    Column("scheduled_for", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True)),
    Column("next_scheduled_at", DateTime(timezone=True)),
    Column("result_count", Integer),
    Column("error_code", String(128)),
    Column("error_detail", Text),
    CheckConstraint(
        "operation IN ('IANA_CATALOGUE_SYNC', 'CZDS_ACCESS_SYNC')",
        name="ck_zone_sync_run_operation",
    ),
    CheckConstraint(
        "state IN ('RUNNING', 'SUCCEEDED', 'FAILED')",
        name="ck_zone_sync_run_state",
    ),
)
Index("ix_zone_sync_run_started", zone_sync_run.c.started_at)

zone_revision = Table(
    "zone_revision",
    metadata,
    Column("revision_id", String(160), primary_key=True),
    Column(
        "zone_name", String(253), ForeignKey("zone_catalog.zone_name"), nullable=False
    ),
    Column("provider_revision", String(512), nullable=False),
    Column(
        "source_kind",
        String(32),
        nullable=False,
        server_default="ICANN_CZDS",
    ),
    Column(
        "previous_revision_id", String(160), ForeignKey("zone_revision.revision_id")
    ),
    Column("state", String(32), nullable=False),
    Column("raw_path", Text),
    Column("raw_digest", String(71)),
    Column("raw_size", BigInteger),
    Column("raw_gzip_encoded", Boolean),
    Column("normalized_object_key", Text),
    Column("normalized_digest", String(71)),
    Column("normalized_artifact_digest", String(71)),
    Column(
        "normalized_artifact_encoding",
        String(16),
        nullable=False,
        server_default="IDENTITY",
    ),
    Column("artifact_deleted_at", DateTime(timezone=True)),
    Column("added_delta_count", BigInteger, nullable=False, server_default="0"),
    Column("removed_delta_count", BigInteger, nullable=False, server_default="0"),
    Column(
        "nameservers_changed_delta_count",
        BigInteger,
        nullable=False,
        server_default="0",
    ),
    Column("reintroduced_delta_count", BigInteger, nullable=False, server_default="0"),
    Column("delegation_count", BigInteger),
    Column("nameserver_record_count", BigInteger),
    Column("rejected_record_count", BigInteger),
    Column("next_checkpoint", Integer, nullable=False, server_default="0"),
    Column("desired_state", String(32), nullable=False, server_default="RUNNING"),
    Column("resume_state", String(32)),
    Column("control_reason", Text),
    Column("control_actor", String(255)),
    Column("control_updated_at", DateTime(timezone=True)),
    Column("failure_code", String(128)),
    Column("failure_detail", Text),
    Column("download_expected_bytes", BigInteger),
    Column("downloaded_bytes", BigInteger, nullable=False, server_default="0"),
    Column("download_started_at", DateTime(timezone=True)),
    Column("transient_deleted_at", DateTime(timezone=True)),
    Column("transient_deleted_bytes", BigInteger),
    Column("transient_delete_reason", String(128)),
    Column(
        "started_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("provider_acquired_at", DateTime(timezone=True)),
    Column("committed_at", DateTime(timezone=True)),
    Column("published_at", DateTime(timezone=True)),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    CheckConstraint(
        "source_kind IN ('ICANN_CZDS', 'EXPERT_TEMPORARY')",
        name="ck_zone_revision_source_kind",
    ),
)
Index("ix_zone_revision_state", zone_revision.c.state, zone_revision.c.updated_at)
Index(
    "uq_zone_provider_revision_non_terminal",
    zone_revision.c.zone_name,
    zone_revision.c.provider_revision,
    unique=True,
    postgresql_where=zone_revision.c.state.not_in(("CANCELLED", "EXPIRED")),
)
Index(
    "ix_zone_revision_zone_started",
    zone_revision.c.zone_name,
    zone_revision.c.started_at,
)

temporary_zone_file_inbox = Table(
    "temporary_zone_file_inbox",
    metadata,
    Column("inbox_id", String(71), primary_key=True),
    Column("event_id", String(160), nullable=False),
    Column("event_source", String(512), nullable=False),
    Column("event_digest", String(71), nullable=False),
    Column("kafka_topic", String(255), nullable=False),
    Column("kafka_partition", Integer, nullable=False),
    Column("kafka_offset", BigInteger, nullable=False),
    Column("temporary_zone_file_id", String(160), nullable=False, unique=True),
    Column("zone_name", String(253), nullable=False),
    Column("previous_temporary_zone_file_id", String(160)),
    Column("source_frontier_id", String(160), nullable=False),
    Column("source_page_url", Text, nullable=False),
    Column("source_snapshot_digest", String(71), nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("content_digest", String(71), nullable=False),
    Column("content_size", BigInteger, nullable=False),
    Column("uncompressed_size", BigInteger, nullable=False),
    Column("delegation_count", BigInteger, nullable=False),
    Column(
        "revision_id",
        String(160),
        ForeignKey("zone_revision.revision_id"),
        nullable=False,
        unique=True,
    ),
    Column("state", String(32), nullable=False),
    Column("error_code", String(128)),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("completed_at", DateTime(timezone=True)),
    UniqueConstraint("event_source", "event_id", name="uq_temporary_zone_source_event"),
    UniqueConstraint(
        "kafka_topic",
        "kafka_partition",
        "kafka_offset",
        name="uq_temporary_zone_coordinate",
    ),
    CheckConstraint(
        "state IN ('PROCESSING', 'ACCEPTED', 'REJECTED')",
        name="ck_temporary_zone_inbox_state",
    ),
    CheckConstraint("content_size > 0", name="ck_temporary_zone_content_size"),
    CheckConstraint(
        "uncompressed_size > 0", name="ck_temporary_zone_uncompressed_size"
    ),
    CheckConstraint("delegation_count > 0", name="ck_temporary_zone_delegation_count"),
)

temporary_zone_file_quarantine = Table(
    "temporary_zone_file_quarantine",
    metadata,
    Column("quarantine_id", String(71), primary_key=True),
    Column("kafka_topic", String(255), nullable=False),
    Column("kafka_partition", Integer, nullable=False),
    Column("kafka_offset", BigInteger, nullable=False),
    Column("payload_digest", String(71), nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("reason_code", String(128), nullable=False),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "kafka_topic",
        "kafka_partition",
        "kafka_offset",
        name="uq_temporary_zone_quarantine_coordinate",
    ),
)

zone_acquisition_request = Table(
    "zone_acquisition_request",
    metadata,
    Column("request_id", String(160), primary_key=True),
    Column(
        "zone_name", String(253), ForeignKey("zone_catalog.zone_name"), nullable=False
    ),
    Column("request_kind", String(32), nullable=False),
    Column("state", String(32), nullable=False),
    Column("requested_by", String(255), nullable=False),
    Column("operator_comment", Text),
    Column(
        "requested_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("claimed_at", DateTime(timezone=True)),
    Column(
        "available_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("lease_owner", String(255)),
    Column("lease_generation", Integer, nullable=False, server_default="0"),
    Column("lease_until", DateTime(timezone=True)),
    Column("attempt_count", Integer, nullable=False, server_default="0"),
    Column("completed_at", DateTime(timezone=True)),
    Column("revision_id", String(160), ForeignKey("zone_revision.revision_id")),
    Column("result_code", String(128)),
    Column("result_detail", Text),
)
Index(
    "ix_zone_acquisition_request_pending",
    zone_acquisition_request.c.state,
    zone_acquisition_request.c.requested_at,
)

delegation_tombstone = Table(
    "delegation_tombstone",
    metadata,
    Column("domain_name", String(253), primary_key=True),
    Column("zone_name", String(253), nullable=False),
    Column("removed_revision_id", String(160), nullable=False),
    Column(
        "removed_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("reintroduced_revision_id", String(160)),
    Column(
        "generation",
        BigInteger,
        CheckConstraint("generation > 0"),
        nullable=False,
        server_default="1",
    ),
)

outbox_event = Table(
    "outbox_event",
    metadata,
    Column("event_id", String(160), primary_key=True),
    Column(
        "revision_id",
        String(160),
        ForeignKey("zone_revision.revision_id"),
        nullable=False,
    ),
    Column("aggregate_key", String(253), nullable=False),
    Column("topic", String(255), nullable=False),
    Column("event_type", String(255), nullable=False),
    Column("payload", JSON),
    Column("payload_size", BigInteger),
    Column("payload_compacted_at", DateTime(timezone=True)),
    Column("payload_digest", String(71), nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("published_at", DateTime(timezone=True)),
    Column("publish_attempts", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
)
Index("ix_zone_outbox_pending", outbox_event.c.published_at, outbox_event.c.created_at)
Index(
    "ix_zone_outbox_revision_pending",
    outbox_event.c.revision_id,
    outbox_event.c.published_at,
)

outbox_event_quarantine = Table(
    "outbox_event_quarantine",
    metadata,
    Column("event_id", String(160), primary_key=True),
    Column("aggregate_key", String(253), nullable=False),
    Column("topic", String(255), nullable=False),
    Column("event_type", String(255), nullable=False),
    Column("payload", JSON),
    Column("payload_size", BigInteger),
    Column("payload_compacted_at", DateTime(timezone=True)),
    Column("payload_digest", String(71), nullable=False),
    Column("original_created_at", DateTime(timezone=True), nullable=False),
    Column("original_published_at", DateTime(timezone=True)),
    Column("original_publish_attempts", Integer, nullable=False),
    Column("original_last_error", Text),
    Column("quarantine_reason", String(128), nullable=False),
    Column(
        "quarantined_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

operator_command = Table(
    "operator_command",
    metadata,
    Column("idempotency_key", String(160), primary_key=True),
    Column("request_digest", String(71), nullable=False),
    Column("actor_id", String(255), nullable=False),
    Column("action", String(64), nullable=False),
    Column("zone_name", String(253)),
    Column("result", JSON, nullable=False),
    Column(
        "recorded_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

service_checkpoint = Table(
    "service_checkpoint",
    metadata,
    Column("checkpoint_name", String(128), primary_key=True),
    Column("checkpoint_value", LargeBinary, nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
