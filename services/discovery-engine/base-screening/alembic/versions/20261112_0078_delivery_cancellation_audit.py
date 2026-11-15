"""Audit exact owner-scoped reconciliation of previously cancelled deliveries."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261112_0078"
down_revision = "20261018_0077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout='5s'")
    op.create_table(
        "delivery_cancellation_command",
        sa.Column("command_id", sa.String(160), primary_key=True),
        sa.Column("actor_id", sa.String(255), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("request_digest", sa.String(71), nullable=False),
        sa.Column("request_payload", JSONB, nullable=False),
        sa.Column(
            "delivery_id",
            sa.String(160),
            sa.ForeignKey("delivery_archive.delivery_id"),
            nullable=False,
        ),
        sa.Column(
            "job_id",
            sa.String(160),
            sa.ForeignKey("cascade_dispatch.job_id"),
            nullable=False,
        ),
        sa.Column("generation", sa.Integer, nullable=False),
        sa.Column(
            "cancel_event_id",
            sa.String(160),
            sa.ForeignKey("outbox_event.event_id"),
            nullable=False,
        ),
        sa.Column("rationale", sa.Text, nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "actor_id",
            "idempotency_key",
            name="uq_delivery_cancellation_command_idempotency",
        ),
        sa.CheckConstraint(
            "generation >= 1", name="ck_delivery_cancellation_generation"
        ),
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
