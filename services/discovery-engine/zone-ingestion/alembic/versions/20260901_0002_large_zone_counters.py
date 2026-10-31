"""Use 64-bit counters for full zone revisions.

Revision ID: 20260901_0002
Revises: 20260901_0001
Create Date: 2026-09-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260901_0002"
down_revision = "20260901_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("zone_revision", "raw_size", type_=sa.BigInteger())
    op.alter_column("zone_revision", "delegation_count", type_=sa.BigInteger())
    op.alter_column("zone_revision", "nameserver_record_count", type_=sa.BigInteger())
    op.alter_column("zone_revision", "rejected_record_count", type_=sa.BigInteger())


def downgrade() -> None:
    op.alter_column("zone_revision", "raw_size", type_=sa.Integer())
    op.alter_column("zone_revision", "delegation_count", type_=sa.Integer())
    op.alter_column("zone_revision", "nameserver_record_count", type_=sa.Integer())
    op.alter_column("zone_revision", "rejected_record_count", type_=sa.Integer())
