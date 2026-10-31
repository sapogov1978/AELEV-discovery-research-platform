"""Link paused or cancelled acquisition requests to their runs.

Revision ID: 20260908_0008
Revises: 20260907_0007
Create Date: 2026-09-08
"""

from __future__ import annotations

from alembic import op

revision = "20260908_0008"
down_revision = "20260907_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE zone_acquisition_request AS request
        SET revision_id = (
            SELECT revision.revision_id
            FROM zone_revision AS revision
            WHERE revision.zone_name = request.zone_name
              AND revision.started_at >= COALESCE(
                  request.claimed_at,
                  request.requested_at
              )
              AND revision.started_at <= request.completed_at
            ORDER BY revision.started_at
            LIMIT 1
        )
        WHERE request.revision_id IS NULL
          AND request.completed_at IS NOT NULL
          AND request.result_code IN ('REVISION_PAUSED', 'REVISION_CANCELLED')
          AND EXISTS (
              SELECT 1
              FROM zone_revision AS revision
              WHERE revision.zone_name = request.zone_name
                AND revision.started_at >= COALESCE(
                    request.claimed_at,
                    request.requested_at
                )
                AND revision.started_at <= request.completed_at
          )
        """)


def downgrade() -> None:
    pass
