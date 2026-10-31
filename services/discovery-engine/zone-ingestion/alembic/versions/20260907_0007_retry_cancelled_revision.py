"""Allow a cancelled provider revision to be acquired again.

Revision ID: 20260907_0007
Revises: 20260901_0006
Create Date: 2026-09-07
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260907_0007"
down_revision = "20260901_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "uq_zone_provider_revision",
        "zone_revision",
        type_="unique",
    )
    op.create_index(
        "uq_zone_provider_revision_non_cancelled",
        "zone_revision",
        ["zone_name", "provider_revision"],
        unique=True,
        postgresql_where=sa.text("state <> 'CANCELLED'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_zone_provider_revision_non_cancelled",
        table_name="zone_revision",
    )
    op.create_unique_constraint(
        "uq_zone_provider_revision",
        "zone_revision",
        ["zone_name", "provider_revision"],
    )
