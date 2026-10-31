"""Index the mutually exclusive operator route lists."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0066"
down_revision = "20261015_0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execute(
        text("""
            CREATE INDEX IF NOT EXISTS ix_cascade_dispatch_frontier_state
            ON cascade_dispatch (frontier_id, state)
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
