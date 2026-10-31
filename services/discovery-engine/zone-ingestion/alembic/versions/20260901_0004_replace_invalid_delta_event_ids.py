"""Replace pre-release delta events with UUID CloudEvent identifiers.

Revision ID: 20260901_0004
Revises: 20260901_0003
Create Date: 2026-09-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260901_0004"
down_revision = "20260901_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbox_event_quarantine",
        sa.Column("event_id", sa.String(length=160), primary_key=True),
        sa.Column("aggregate_key", sa.String(length=253), nullable=False),
        sa.Column("topic", sa.String(length=255), nullable=False),
        sa.Column("event_type", sa.String(length=255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_digest", sa.String(length=71), nullable=False),
        sa.Column("original_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("original_published_at", sa.DateTime(timezone=True)),
        sa.Column("original_publish_attempts", sa.Integer(), nullable=False),
        sa.Column("original_last_error", sa.Text()),
        sa.Column("quarantine_reason", sa.String(length=128), nullable=False),
        sa.Column(
            "quarantined_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.execute(
        "INSERT INTO outbox_event_quarantine ("
        "event_id, aggregate_key, topic, event_type, payload, payload_digest, "
        "original_created_at, original_published_at, original_publish_attempts, "
        "original_last_error, quarantine_reason"
        ") SELECT event_id, aggregate_key, topic, event_type, payload, "
        "payload_digest, created_at, published_at, publish_attempts, last_error, "
        "'INVALID_CLOUDEVENT_ID' FROM outbox_event "
        "WHERE event_type = 'com.aelev.domain-delegation-delta-batch.v1' "
        "AND event_id LIKE 'domain-delta:%'"
    )
    op.execute(
        "WITH removed AS ("
        "DELETE FROM outbox_event "
        "WHERE event_type = 'com.aelev.domain-delegation-delta-batch.v1' "
        "AND event_id LIKE 'domain-delta:%' "
        "RETURNING payload -> 'data' ->> 'revision_id' AS revision_id"
        ") UPDATE zone_revision SET state = 'COMMITTED', next_checkpoint = 0, "
        "published_at = NULL, updated_at = now() "
        "WHERE revision_id IN (SELECT DISTINCT revision_id FROM removed)"
    )


def downgrade() -> None:
    op.drop_table("outbox_event_quarantine")
