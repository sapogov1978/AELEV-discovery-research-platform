"""Persist the random initial cohort before any research network operation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261124_0079"
down_revision = "20261112_0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout='5s'")
    op.create_table(
        "frontier_batch",
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column("seed", sa.String(36), nullable=False),
        sa.Column("actor", sa.String(240), nullable=False),
        sa.Column("rationale", sa.Text, nullable=False),
        sa.Column("request_digest", sa.String(71), nullable=False),
        sa.Column("eligible_count", sa.BigInteger, nullable=False),
        sa.Column("selected_ids", JSONB, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result", JSONB),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('RUNNING','COMPLETED','INCOMPLETE')",
            name="ck_frontier_batch_state",
        ),
        sa.CheckConstraint(
            "jsonb_array_length(selected_ids)<=10", name="ck_frontier_batch_limit"
        ),
    )


def downgrade() -> None:
    raise RuntimeError("Random cohort audit history must not be deleted")
