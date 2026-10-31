"""Fence and schedule independent zone acquisition jobs."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261003_0013"
down_revision = "20260913_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in (
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("lease_owner", sa.String(255)),
        sa.Column("lease_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    ):
        op.add_column("zone_acquisition_request", column)


def downgrade() -> None:
    for name in (
        "attempt_count",
        "lease_until",
        "lease_generation",
        "lease_owner",
        "available_at",
    ):
        op.drop_column("zone_acquisition_request", name)
