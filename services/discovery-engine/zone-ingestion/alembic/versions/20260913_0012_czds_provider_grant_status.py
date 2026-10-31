"""Persist authoritative CZDS request status and expiry.

Revision ID: 20260913_0012
Revises: 20260913_0011
Create Date: 2026-09-13
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260913_0012"
down_revision = "20260913_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("zone_access_grant", sa.Column("provider_request_id", sa.String(160)))
    op.add_column("zone_access_grant", sa.Column("provider_status", sa.String(64)))
    op.add_column("zone_access_grant", sa.Column("provider_auto_renew", sa.Boolean()))
    op.add_column(
        "zone_access_grant",
        sa.Column("provider_checked_at", sa.DateTime(timezone=True)),
    )
    op.create_unique_constraint(
        "uq_zone_grant_provider_request",
        "zone_access_grant",
        ["provider", "provider_request_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_zone_grant_provider_request",
        "zone_access_grant",
        type_="unique",
    )
    op.drop_column("zone_access_grant", "provider_checked_at")
    op.drop_column("zone_access_grant", "provider_auto_renew")
    op.drop_column("zone_access_grant", "provider_status")
    op.drop_column("zone_access_grant", "provider_request_id")
