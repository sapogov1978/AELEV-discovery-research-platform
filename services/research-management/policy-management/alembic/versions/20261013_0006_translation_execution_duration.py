"""Preserve measured execution time without inventing historical durations."""

import sqlalchemy as sa

from alembic import op

revision = "20261013_0006"
down_revision = "20261013_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "policy_translation_line",
        sa.Column("execution_duration_ms", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        "ck_pms_translation_execution_duration",
        "policy_translation_line",
        "execution_duration_ms BETWEEN 0 AND 9007199254740991",
    )


def downgrade() -> None:
    raise RuntimeError("Translation execution measurements must be preserved")
