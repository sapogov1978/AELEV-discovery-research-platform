"""Converge historical upgrades and fresh databases on descending priority."""

from alembic import op
from sqlalchemy import text

revision = "20261018_0077"
down_revision = "20261017_0076"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("SET LOCAL lock_timeout='5s'"))
    connection.execute(text("SET LOCAL statement_timeout='5min'"))
    connection.execute(
        text("""
        DO $$ BEGIN
            IF coalesce(pg_get_indexdef(to_regclass('ix_frontier_skip_recheck')), '')
               NOT LIKE '%priority DESC%' THEN
                DROP INDEX IF EXISTS ix_frontier_skip_recheck;
                CREATE INDEX ix_frontier_skip_recheck ON frontier_item
                    (skip_recheck_stage, next_attempt_at, priority DESC, frontier_id)
                    WHERE skip_recheck_stage IS NOT NULL;
            END IF;
        END $$
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
