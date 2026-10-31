"""Preserve quarantine audit while tracking successfully replayed inputs."""

from alembic import op
from sqlalchemy import text

from base_screening.migration_history import apply_snapshot

revision = "20261015_0072"
down_revision = "20261015_0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            ALTER TABLE quarantined_event
            ADD COLUMN IF NOT EXISTS resolved_at timestamptz,
            ADD COLUMN IF NOT EXISTS resolution_code varchar(128)
        """)
    )
    apply_snapshot(connection, "0072.sql")


def downgrade() -> None:
    raise RuntimeError("Resolved quarantine audit cannot be removed")
