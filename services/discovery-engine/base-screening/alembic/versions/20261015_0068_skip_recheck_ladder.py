"""Persist the staged SKIP recheck ladder."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0068"
down_revision = "20261015_0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            ALTER TABLE frontier_item
            ADD COLUMN IF NOT EXISTS skip_recheck_stage varchar(16);
            ALTER TABLE frontier_item
            DROP CONSTRAINT IF EXISTS ck_frontier_skip_recheck_stage;
            ALTER TABLE frontier_item
            ADD CONSTRAINT ck_frontier_skip_recheck_stage
            CHECK (
                skip_recheck_stage IS NULL
                OR skip_recheck_stage IN (
                    'RECHECK10','RECHECK30','RECHECK100',
                    'RECHECK300','RECHECK1000'
                )
            )
        """)
    )
    connection.execute(
        text("""
            UPDATE frontier_item
            SET skip_recheck_stage = 'RECHECK10',
                next_attempt_at = CASE
                    WHEN next_attempt_at IS NULL
                      OR next_attempt_at > now() + interval '10 days'
                        THEN now() + interval '10 days'
                    ELSE next_attempt_at
                END,
                updated_at = now()
            WHERE state = 'SKIP'
        """)
    )
    connection.execute(
        text("""
            CREATE INDEX IF NOT EXISTS ix_frontier_skip_recheck
            ON frontier_item (
                skip_recheck_stage, next_attempt_at, priority, frontier_id
            )
            WHERE skip_recheck_stage IS NOT NULL
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
