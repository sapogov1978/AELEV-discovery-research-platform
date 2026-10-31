"""Keep the frontier worker registry current rather than historical."""

from alembic import op
from sqlalchemy import inspect, text

revision = "20261015_0074"
down_revision = "20261015_0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            DELETE FROM frontier_worker AS worker
            WHERE worker.heartbeat_at < now() - interval '5 minutes'
              AND NOT EXISTS (
                  SELECT 1 FROM frontier_item AS item
                  WHERE item.worker_id = worker.worker_id
                    AND item.state IN ('RUNNING', 'EXPLORING')
                    AND item.lease_expires_at >= now()
              )
        """)
    )
    indexes = {
        index["name"] for index in inspect(connection).get_indexes("frontier_worker")
    }
    if "ix_frontier_worker_heartbeat" not in indexes:
        op.create_index(
            "ix_frontier_worker_heartbeat",
            "frontier_worker",
            ["heartbeat_at"],
        )


def downgrade() -> None:
    op.drop_index("ix_frontier_worker_heartbeat", table_name="frontier_worker")
