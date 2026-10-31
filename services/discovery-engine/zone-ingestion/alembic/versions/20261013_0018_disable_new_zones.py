"""Keep newly discovered IANA zones disabled until an operator enables them."""

from alembic import op

revision = "20261013_0018"
down_revision = "20261007_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE zone_catalog ALTER COLUMN enabled SET DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE zone_catalog ALTER COLUMN enabled SET DEFAULT true")
