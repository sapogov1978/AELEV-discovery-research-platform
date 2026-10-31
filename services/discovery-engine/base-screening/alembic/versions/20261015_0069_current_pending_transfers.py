"""Suppress duplicate pending handoffs for the same frontier item."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0069"
down_revision = "20261015_0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            WITH ranked AS (
                SELECT dispatch.job_id,
                       row_number() OVER (
                           PARTITION BY dispatch.frontier_id
                           ORDER BY dispatch.generation DESC,
                                    dispatch.created_at DESC,
                                    dispatch.job_id DESC
                       ) AS position
                FROM cascade_dispatch AS dispatch
                WHERE dispatch.state NOT IN ('CANCEL_PENDING', 'CANCELLED')
            ), superseded AS (
                UPDATE outbox_event AS event
                SET state = 'SUPERSEDED'
                FROM ranked
                WHERE ranked.position > 1
                  AND event.state = 'PENDING'
                  AND event.event_type =
                      'com.aelev.discovery-stage-command.v1'
                  AND convert_from(event.payload, 'UTF8')::jsonb
                      #>> '{data,job_id}' = ranked.job_id
                  AND convert_from(event.payload, 'UTF8')::jsonb
                      #>> '{data,action}' = 'REQUEST'
                RETURNING convert_from(event.payload, 'UTF8')::jsonb
                    #>> '{data,job_id}' AS job_id
            )
            UPDATE cascade_dispatch AS dispatch
            SET state = 'CANCELLED'
            FROM superseded
            WHERE dispatch.job_id = superseded.job_id
        """)
    )
    connection.execute(
        text("""
            CREATE UNIQUE INDEX IF NOT EXISTS
                uq_cascade_dispatch_active_frontier
            ON cascade_dispatch (frontier_id)
            WHERE state NOT IN ('CANCEL_PENDING', 'CANCELLED')
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
