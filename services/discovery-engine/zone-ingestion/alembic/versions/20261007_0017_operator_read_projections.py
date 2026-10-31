"""Preserve the owner's last complete delivery view across API restarts."""

from aelev_delivery.read_projection import create_projection_tables

from alembic import op

revision = "20261007_0017"
down_revision = "20261007_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_projection_tables(op.get_bind())


def downgrade() -> None:
    op.drop_table("operator_read_cache")
    op.drop_table("operator_read_snapshot")
