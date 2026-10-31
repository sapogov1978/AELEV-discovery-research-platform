"""Install the current Base Screening throughput projection."""

from alembic import op

from base_screening.migration_history import apply_snapshot

revision = "20261014_0063"
down_revision = "20261013_0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_snapshot(op.get_bind(), "0063.sql")


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
