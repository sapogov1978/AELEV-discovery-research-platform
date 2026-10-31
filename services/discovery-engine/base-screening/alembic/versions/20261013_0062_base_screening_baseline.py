"""Create the current Base Screening schema without retired service roles."""

from alembic import op

from base_screening.migration_history import apply_snapshot

revision = "20261013_0062"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    apply_snapshot(op.get_bind(), "0062.sql")


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
