"""Create canonical policy and localization storage."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261012_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "policy_stream",
        sa.Column("policy_key", sa.String(160), primary_key=True),
        sa.Column(
            "activation_sequence", sa.BigInteger(), nullable=False, server_default="0"
        ),
    )
    op.create_table(
        "policy_version",
        sa.Column("policy_id", sa.String(36), primary_key=True),
        sa.Column("policy_key", sa.String(160), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("policy_ref", sa.String(71), nullable=False, unique=True),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("activated_by", sa.String(255)),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("policy_key", "version", name="uq_policy_version"),
        sa.CheckConstraint(
            "state IN ('DRAFT','ACTIVE','RETIRED')", name="ck_policy_state"
        ),
    )
    op.create_index(
        "uq_policy_active",
        "policy_version",
        ["policy_key"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE'"),
    )
    op.create_table(
        "policy_localization",
        sa.Column(
            "policy_ref",
            sa.String(71),
            sa.ForeignKey("policy_version.policy_ref"),
            primary_key=True,
        ),
        sa.Column("target_language", sa.String(35), primary_key=True),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("translated_lines", postgresql.JSONB()),
        sa.Column("localization_ref", sa.String(71)),
        sa.Column("error_code", sa.String(128)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "state IN ('PENDING','READY','FAILED')", name="ck_policy_localization_state"
        ),
    )
    op.create_table(
        "policy_translation_line",
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column("policy_ref", sa.String(71), nullable=False),
        sa.Column("target_language", sa.String(35), nullable=False),
        sa.Column("line_index", sa.Integer(), nullable=False),
        sa.Column("source_digest", sa.String(71), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("translated_text", sa.Text()),
        sa.Column("error_code", sa.String(128)),
        sa.UniqueConstraint(
            "policy_ref",
            "target_language",
            "line_index",
            name="uq_policy_translation_line",
        ),
        sa.ForeignKeyConstraint(
            ["policy_ref", "target_language"],
            ["policy_localization.policy_ref", "policy_localization.target_language"],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "localization_request",
        sa.Column("request_id", sa.String(160), primary_key=True),
        sa.Column("request_digest", sa.String(71), nullable=False),
        sa.Column("policy_key", sa.String(160), nullable=False),
        sa.Column("policy_ref", sa.String(71), nullable=False),
        sa.Column("target_language", sa.String(35), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_localization_request_waiting",
        "localization_request",
        ["policy_ref", "target_language", "state"],
    )
    op.create_table(
        "inbox_event",
        sa.Column("event_source", sa.String(512), primary_key=True),
        sa.Column("event_id", sa.String(160), primary_key=True),
        sa.Column("payload_digest", sa.String(71), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.Column("topic", sa.String(255), nullable=False),
        sa.Column("kafka_partition", sa.Integer(), nullable=False),
        sa.Column("kafka_offset", sa.BigInteger(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "topic",
            "kafka_partition",
            "kafka_offset",
            name="uq_pms_inbox_coordinate",
        ),
    )
    op.create_table(
        "outbox_event",
        sa.Column("event_id", sa.String(160), primary_key=True),
        sa.Column("event_type", sa.String(160), nullable=False),
        sa.Column("topic", sa.String(255), nullable=False),
        sa.Column("partition_key", sa.String(160), nullable=False),
        sa.Column("payload_digest", sa.String(71), nullable=False),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_pms_outbox_pending", "outbox_event", ["state", "created_at"])


def downgrade() -> None:
    op.drop_table("outbox_event")
    op.drop_table("inbox_event")
    op.drop_table("localization_request")
    op.drop_table("policy_translation_line")
    op.drop_table("policy_localization")
    op.drop_index("uq_policy_active", table_name="policy_version")
    op.drop_table("policy_version")
    op.drop_table("policy_stream")
