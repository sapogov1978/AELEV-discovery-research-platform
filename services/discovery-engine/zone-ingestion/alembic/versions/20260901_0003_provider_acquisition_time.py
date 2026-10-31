"""Record provider acquisition time used by CZDS rate limiting.

Revision ID: 20260901_0003
Revises: 20260901_0002
Create Date: 2026-09-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260901_0003"
down_revision = "20260901_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "zone_revision",
        sa.Column("provider_acquired_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        "UPDATE zone_revision SET provider_acquired_at = started_at "
        "WHERE raw_size IS NOT NULL"
    )
    op.execute(
        "UPDATE zone_revision SET state = 'OUTBOX_READY', published_at = NULL "
        "WHERE state = 'PUBLISHED' AND EXISTS ("
        "SELECT 1 FROM outbox_event "
        "WHERE outbox_event.aggregate_key = zone_revision.zone_name "
        "AND outbox_event.published_at IS NULL)"
    )


def downgrade() -> None:
    op.drop_column("zone_revision", "provider_acquired_at")
