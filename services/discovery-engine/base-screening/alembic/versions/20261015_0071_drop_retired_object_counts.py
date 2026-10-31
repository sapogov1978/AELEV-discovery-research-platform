"""Remove retained-count metrics owned by retired link tables."""

from alembic import op

from base_screening.migration_history import apply_snapshot

revision = "20261015_0071"
down_revision = "20261015_0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_snapshot(op.get_bind(), "0071.sql")


def downgrade() -> None:
    raise RuntimeError("Retired Base Screening link metrics cannot be restored")
