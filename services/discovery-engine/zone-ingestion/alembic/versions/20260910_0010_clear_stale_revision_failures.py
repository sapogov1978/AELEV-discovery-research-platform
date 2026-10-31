"""Clear failure details from successfully processed zone revisions.

Revision ID: 20260910_0010
Revises: 20260909_0009
Create Date: 2026-09-10
"""

from __future__ import annotations

from alembic import op

revision = "20260910_0010"
down_revision = "20260909_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE zone_revision
        SET failure_code = NULL,
            failure_detail = NULL
        WHERE state IN ('COMMITTED', 'DIFFING', 'OUTBOX_READY', 'PUBLISHED')
          AND (failure_code IS NOT NULL OR failure_detail IS NOT NULL)
        """)


def downgrade() -> None:
    pass
