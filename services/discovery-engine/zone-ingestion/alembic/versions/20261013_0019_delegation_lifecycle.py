"""Persist authoritative delegation generations for lifecycle publication."""

import sqlalchemy as sa

from alembic import op

revision = "20261013_0019"
down_revision = "20261013_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "delegation_tombstone",
        sa.Column("generation", sa.BigInteger(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_delegation_tombstone_generation_positive",
        "delegation_tombstone",
        "generation > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_delegation_tombstone_generation_positive",
        "delegation_tombstone",
        type_="check",
    )
    op.drop_column("delegation_tombstone", "generation")
