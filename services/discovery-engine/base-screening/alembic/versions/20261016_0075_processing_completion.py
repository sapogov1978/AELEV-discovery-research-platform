"""Track completed routing outcomes including technical and operator decisions."""

import sqlalchemy as sa
from alembic import op

from base_screening.migration_history import apply_snapshot

revision = "20261016_0075"
down_revision = "20261015_0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    columns = {
        column["name"] for column in sa.inspect(connection).get_columns("frontier_item")
    }
    if "processing_completed_at" not in columns:
        op.add_column(
            "frontier_item",
            sa.Column("processing_completed_at", sa.DateTime(timezone=True)),
        )
    connection.execute(
        sa.text("""
            UPDATE frontier_item AS item
            SET processing_completed_at = CASE
                WHEN item.state IN ('RUNNING', 'EXPLORING') THEN greatest(
                    item.triage_observed_at,
                    (SELECT max(command.recorded_at)
                     FROM frontier_operator_command AS command
                     WHERE command.frontier_id = item.frontier_id
                       AND command.command_type IN ('ACCEPT', 'REJECT')),
                    (SELECT max(dispatch.created_at)
                     FROM cascade_dispatch AS dispatch
                     WHERE dispatch.frontier_id = item.frontier_id
                       AND dispatch.state NOT IN ('CANCEL_PENDING', 'CANCELLED'))
                )
                ELSE item.updated_at
            END
            WHERE item.processing_completed_at IS NULL
              AND (item.state NOT IN (
                      'DISCOVERED', 'RUNNING', 'EXPLORING', 'RETRY_SCHEDULED'
                   ) OR item.skip_recheck_stage IS NOT NULL
                   OR EXISTS (
                       SELECT 1 FROM cascade_dispatch AS dispatch
                       WHERE dispatch.frontier_id = item.frontier_id
                         AND dispatch.state NOT IN ('CANCEL_PENDING', 'CANCELLED')
                   ))
        """)
    )
    apply_snapshot(connection, "0075.sql")


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
