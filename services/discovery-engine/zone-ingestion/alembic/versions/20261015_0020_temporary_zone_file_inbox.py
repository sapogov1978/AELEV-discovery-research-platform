"""Accept expert temporary zone files through a durable Kafka inbox."""

import sqlalchemy as sa

from alembic import op

revision = "20261015_0020"
down_revision = "20261013_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "zone_revision",
        sa.Column(
            "source_kind",
            sa.String(length=32),
            nullable=False,
            server_default="ICANN_CZDS",
        ),
    )
    op.create_check_constraint(
        "ck_zone_revision_source_kind",
        "zone_revision",
        "source_kind IN ('ICANN_CZDS', 'EXPERT_TEMPORARY')",
    )
    op.create_table(
        "temporary_zone_file_inbox",
        sa.Column("inbox_id", sa.String(length=71), nullable=False),
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("event_source", sa.String(length=512), nullable=False),
        sa.Column("event_digest", sa.String(length=71), nullable=False),
        sa.Column("kafka_topic", sa.String(length=255), nullable=False),
        sa.Column("kafka_partition", sa.Integer(), nullable=False),
        sa.Column("kafka_offset", sa.BigInteger(), nullable=False),
        sa.Column("temporary_zone_file_id", sa.String(length=160), nullable=False),
        sa.Column("zone_name", sa.String(length=253), nullable=False),
        sa.Column("previous_temporary_zone_file_id", sa.String(length=160)),
        sa.Column("source_frontier_id", sa.String(length=160), nullable=False),
        sa.Column("source_page_url", sa.Text(), nullable=False),
        sa.Column("source_snapshot_digest", sa.String(length=71), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_digest", sa.String(length=71), nullable=False),
        sa.Column("content_size", sa.BigInteger(), nullable=False),
        sa.Column("uncompressed_size", sa.BigInteger(), nullable=False),
        sa.Column("delegation_count", sa.BigInteger(), nullable=False),
        sa.Column("revision_id", sa.String(length=160), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=128)),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("content_size > 0", name="ck_temporary_zone_content_size"),
        sa.CheckConstraint(
            "delegation_count > 0", name="ck_temporary_zone_delegation_count"
        ),
        sa.CheckConstraint(
            "state IN ('PROCESSING', 'ACCEPTED', 'REJECTED')",
            name="ck_temporary_zone_inbox_state",
        ),
        sa.CheckConstraint(
            "uncompressed_size > 0",
            name="ck_temporary_zone_uncompressed_size",
        ),
        sa.ForeignKeyConstraint(["revision_id"], ["zone_revision.revision_id"]),
        sa.PrimaryKeyConstraint("inbox_id"),
        sa.UniqueConstraint("revision_id"),
        sa.UniqueConstraint("temporary_zone_file_id"),
        sa.UniqueConstraint(
            "event_source", "event_id", name="uq_temporary_zone_source_event"
        ),
        sa.UniqueConstraint(
            "kafka_topic",
            "kafka_partition",
            "kafka_offset",
            name="uq_temporary_zone_coordinate",
        ),
    )
    op.create_table(
        "temporary_zone_file_quarantine",
        sa.Column("quarantine_id", sa.String(length=71), nullable=False),
        sa.Column("kafka_topic", sa.String(length=255), nullable=False),
        sa.Column("kafka_partition", sa.Integer(), nullable=False),
        sa.Column("kafka_offset", sa.BigInteger(), nullable=False),
        sa.Column("payload_digest", sa.String(length=71), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.Column("reason_code", sa.String(length=128), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("quarantine_id"),
        sa.UniqueConstraint(
            "kafka_topic",
            "kafka_partition",
            "kafka_offset",
            name="uq_temporary_zone_quarantine_coordinate",
        ),
    )


def downgrade() -> None:
    op.drop_table("temporary_zone_file_quarantine")
    op.drop_table("temporary_zone_file_inbox")
    op.drop_constraint("ck_zone_revision_source_kind", "zone_revision", type_="check")
    op.drop_column("zone_revision", "source_kind")
