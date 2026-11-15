"""Owned queue schema; numbered definitions preserve historical migrations."""

from aelev_runtime.process_control import tables_v1
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID


def queue_metadata(*, schema_version: int = 13) -> MetaData:
    """Canonical head; version one is frozen for its original migration."""
    metadata = MetaData()
    tables_v1(metadata)
    if schema_version >= 12:
        Table(
            "stage_compute_submission",
            metadata,
            Column(
                "job_id", String(160), ForeignKey("stage_job.job_id"), primary_key=True
            ),
            Column("generation", BigInteger, primary_key=True),
            Column("attempt", Integer, primary_key=True),
            Column("worker_id", String(255), nullable=False),
            Column("request_id", String(256), nullable=False),
            Column("release_digest", String(71), nullable=False),
            Column("request_body", LargeBinary, nullable=False),
            Column("request_digest", String(71), nullable=False),
            Column("state", String(24), nullable=False),
            Column("response_body", LargeBinary),
            Column("response_digest", String(71)),
            Column("code", String(120)),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            Column("received_at", DateTime(timezone=True)),
            Column("completed_at", DateTime(timezone=True)),
            *(
                [
                    Column(
                        "submission_id",
                        UUID(as_uuid=True),
                        nullable=False,
                        unique=True,
                        server_default=func.gen_random_uuid(),
                    )
                ]
                if schema_version >= 13
                else []
            ),
            CheckConstraint("attempt>0"),
            CheckConstraint("octet_length(request_body)<=1048576"),
            CheckConstraint(
                "request_digest='sha256:'||encode(sha256(request_body),'hex')"
            ),
            CheckConstraint(
                "state IN ('SENDING','RECEIVED','UNKNOWN',"
                "'COMPLETED','NOT_SENT','RECONCILED')"
            ),
            CheckConstraint("octet_length(response_body)<=1048576"),
            CheckConstraint(
                "(response_body IS NULL AND response_digest IS NULL) OR "
                "(response_body IS NOT NULL AND response_digest IS NOT NULL AND "
                "response_digest='sha256:'||encode(sha256(response_body),'hex'))"
            ),
        )
    if schema_version >= 13:
        Table(
            "stage_compute_reconciliation",
            metadata,
            Column("command_id", String(160), primary_key=True),
            Column(
                "submission_id",
                UUID(as_uuid=True),
                ForeignKey("stage_compute_submission.submission_id"),
                nullable=False,
                unique=True,
            ),
            Column("action", String(16), nullable=False),
            Column("actor", String(240), nullable=False),
            Column("rationale", Text, nullable=False),
            Column("request_body", LargeBinary, nullable=False),
            Column("request_digest", String(71), nullable=False),
            Column("response", JSONB, nullable=False),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            CheckConstraint("action IN ('RETRY','ABANDON')"),
            CheckConstraint("length(btrim(rationale)) BETWEEN 1 AND 1000"),
            CheckConstraint("octet_length(request_body)<=16384"),
            CheckConstraint(
                "request_digest='sha256:'||encode(sha256(request_body),'hex')"
            ),
        )
    if schema_version >= 11:
        Table(
            "stage_training_cycle",
            metadata,
            Column("job_id", String(36), primary_key=True),
            Column("phase", String(32), nullable=False),
            Column("plan", JSONB, nullable=False),
            Column("plan_digest", String(71), nullable=False),
            Column("checkpoint", JSONB, nullable=False),
            Column("operator_revision", BigInteger, nullable=False),
            Column(
                "updated_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
        Table(
            "stage_model_selection",
            metadata,
            Column("slot", Integer, primary_key=True),
            Column("revision", BigInteger, nullable=False),
            Column("job_id", String(36), nullable=False),
            Column("release", JSONB, nullable=False),
            Column("digest", String(71), nullable=False),
            Column("previous_release", JSONB, nullable=False),
            Column(
                "selected_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            CheckConstraint("slot=1", name="stage_model_selection_singleton"),
        )
    if schema_version >= 10:
        Table(
            "stage_site_snapshot",
            metadata,
            Column("snapshot_id", String(71), primary_key=True),
            Column("job_id", String(160), nullable=False),
            Column("attempt", Integer, nullable=False),
            Column("url", Text, nullable=False),
            Column("status", Integer, nullable=False),
            Column("headers", JSONB, nullable=False),
            Column("body", LargeBinary, nullable=False),
            Column("body_digest", String(71), nullable=False),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
        Table(
            "stage_single_step",
            metadata,
            Column("request_id", String(36), primary_key=True),
            Column("actor", Text, nullable=False),
            Column("state", String(16), nullable=False),
            Column("job_id", String(160)),
            Column("model_digest", String(71), nullable=False),
            Column("lease_until", DateTime(timezone=True)),
            Column(
                "created_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            Column("finished_at", DateTime(timezone=True)),
            Column("error_code", String(128)),
        )
    if schema_version >= 9:
        Table(
            "stage_training_job",
            metadata,
            Column("job_id", String(36), primary_key=True),
            Column("idempotency_key", String(160), nullable=False, unique=True),
            Column("request_digest", String(71), nullable=False),
            Column("actor", Text, nullable=False),
            Column("forced", Boolean, nullable=False, server_default="false"),
            Column("state", String(32), nullable=False),
            Column("corpus_digest", String(71), nullable=False),
            Column("corpus", JSONB, nullable=False),
            Column("baseline_digest", String(71)),
            Column("attempt", Integer, nullable=False, server_default="0"),
            Column("worker_id", String(255)),
            Column("lease_until", DateTime(timezone=True)),
            Column("reason", String(128)),
            Column("result", JSONB),
            Column(
                "created_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            Column("finished_at", DateTime(timezone=True)),
        )
        Table(
            "stage_training_artifact",
            metadata,
            Column("job_id", String(36), primary_key=True),
            Column("digest", String(71), nullable=False),
            Column("payload", LargeBinary, nullable=False),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
    if schema_version >= 8:
        Table(
            "stage_assessment",
            metadata,
            Column("job_id", String(160), primary_key=True),
            Column("attempt", Integer, primary_key=True),
            Column("model_digest", String(71), index=True),
            Column("outcome", String(32), nullable=False),
            Column("result", JSONB, nullable=False),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
        Table(
            "stage_operator_decision",
            metadata,
            Column("idempotency_key", String(160), primary_key=True),
            Column("decision_id", String(36), nullable=False, unique=True),
            Column("job_id", String(160), nullable=False, index=True),
            Column("actor", Text, nullable=False),
            Column("request_digest", String(71), nullable=False),
            Column("request", JSONB, nullable=False),
            Column("response", JSONB, nullable=False),
            Column(
                "recorded_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
    if schema_version >= 7:
        Table(
            "stage_runtime_status",
            metadata,
            Column("role", String(64), primary_key=True),
            Column("worker_id", String(255), primary_key=True),
            Column(
                "heartbeat_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
            Column("blocker", String(128)),
            Column("model_ref", Text),
            *([Column("model_info", JSONB)] if schema_version >= 9 else []),
        )
    if schema_version >= 3:
        from aelev_delivery.schema import tables_v1 as delivery_tables

        delivery_tables(metadata)
    if schema_version >= 4:
        from aelev_delivery.read_projection import projection_tables
        from aelev_delivery.schema import count_tables

        count_tables(metadata)
        projection_tables(metadata)
    Table(
        "stage_identity",
        metadata,
        Column("owner", String(64), primary_key=True),
        Column("schema_version", Integer, nullable=False),
    )
    Table(
        "stage_model_replica",
        metadata,
        Column("bundle_digest", String(71), primary_key=True),
        Column("model_ref", String(512), nullable=False),
        Column("files", JSONB, nullable=False),
        Column(
            "received_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
    )
    Table(
        "stage_inbox",
        metadata,
        Column("event_id", String(160), primary_key=True),
        Column("digest", String(71), nullable=False),
        Column("payload", LargeBinary, nullable=False),
        Column(
            "recorded_at",
            DateTime(timezone=True),
            server_default=func.now(),
            nullable=False,
        ),
    )
    if schema_version >= 5:
        Table(
            "domain_delegation_lifecycle",
            metadata,
            Column("domain_name", String(253), primary_key=True),
            Column("zone_name", String(253), nullable=False),
            Column("delegation_generation", BigInteger, nullable=False),
            Column("state", String(16), nullable=False),
            Column("zone_revision_id", String(160), nullable=False),
            Column("event_id", String(160), nullable=False),
            Column(
                "updated_at",
                DateTime(timezone=True),
                nullable=False,
                server_default=func.now(),
            ),
        )
    Table(
        "stage_replica_chunk",
        metadata,
        Column("bundle_digest", String(71), primary_key=True),
        Column("part_index", Integer, primary_key=True),
        Column("archive_digest", String(71), nullable=False),
        Column("model_ref", String(512), nullable=False),
        Column("part_count", Integer, nullable=False),
        Column("archive_size", Integer, nullable=False),
        Column("payload", LargeBinary, nullable=False),
    )
    Table(
        "stage_quarantine",
        metadata,
        Column("coordinate", String(512), primary_key=True),
        Column("digest", String(71), nullable=False),
        Column("reason", Text, nullable=False),
        Column("payload", LargeBinary, nullable=False),
        Column(
            "recorded_at",
            DateTime(timezone=True),
            server_default=func.now(),
            nullable=False,
        ),
    )
    Table(
        "stage_job",
        metadata,
        Column("job_id", String(160), primary_key=True),
        Column("frontier_id", String(160), nullable=False, index=True),
        Column("generation", Integer, nullable=False),
        Column("stage", String(32), nullable=False),
        Column("state", String(32), nullable=False),
        Column("context", JSONB, nullable=False),
        Column("attempt", Integer, nullable=False, server_default="0"),
        *(
            [Column("failure_count", Integer, nullable=False, server_default="0")]
            if schema_version >= 2
            else []
        ),
        Column("worker_id", String(255)),
        Column("lease_until", DateTime(timezone=True)),
        Column(
            "available_at",
            DateTime(timezone=True),
            server_default=func.now(),
            nullable=False,
        ),
        Column("result", JSONB),
        Column("outcome", String(32)),
        *(
            [Column("review_pending", Boolean, nullable=False, server_default="false")]
            if schema_version >= 8
            else []
        ),
        Column("error_code", String(128)),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=func.now(),
            nullable=False,
        ),
        Column("finished_at", DateTime(timezone=True)),
    )
    Table(
        "stage_outbox",
        metadata,
        Column("event_id", String(160), primary_key=True),
        Column("topic", String(255), nullable=False),
        Column("partition_key", String(160), nullable=False),
        Column("payload", LargeBinary, nullable=False),
        Column("published_at", DateTime(timezone=True)),
        Column("attempt", Integer, nullable=False, server_default="0"),
        *([Column("job_id", String(160), index=True)] if schema_version >= 7 else []),
        *(
            [
                Column(
                    "created_at",
                    DateTime(timezone=True),
                    nullable=False,
                    server_default=func.now(),
                    index=True,
                )
            ]
            if schema_version >= 3
            else []
        ),
    )
    return metadata
