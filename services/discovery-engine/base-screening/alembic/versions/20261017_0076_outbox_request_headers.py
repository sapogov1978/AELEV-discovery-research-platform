"""Project small outbox request headers for bounded transfer statistics."""

from alembic import op
from sqlalchemy import text

from base_screening.migration_history import apply_snapshot

revision = "20261017_0076"
down_revision = "20261016_0075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("SET LOCAL lock_timeout='5s'"))
    connection.execute(text("SET LOCAL statement_timeout='5min'"))
    connection.execute(text("LOCK TABLE outbox_event IN SHARE ROW EXCLUSIVE MODE"))
    apply_snapshot(connection, "0076.sql")


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
