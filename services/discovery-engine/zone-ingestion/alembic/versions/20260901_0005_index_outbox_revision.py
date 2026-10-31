"""Index outbox batches by their owning zone revision.

Revision ID: 20260901_0005
Revises: 20260901_0004
Create Date: 2026-09-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260901_0005"
down_revision = "20260901_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_event",
        sa.Column("revision_id", sa.String(length=160), nullable=True),
    )
    op.execute(
        "UPDATE outbox_event SET revision_id = payload -> 'data' ->> 'revision_id'"
    )
    op.alter_column("outbox_event", "revision_id", nullable=False)
    op.create_foreign_key(
        "fk_zone_outbox_revision",
        "outbox_event",
        "zone_revision",
        ["revision_id"],
        ["revision_id"],
    )
    op.create_index(
        "ix_zone_outbox_revision_pending",
        "outbox_event",
        ["revision_id", "published_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_zone_outbox_revision_pending", table_name="outbox_event")
    op.drop_constraint("fk_zone_outbox_revision", "outbox_event", type_="foreignkey")
    op.drop_column("outbox_event", "revision_id")
