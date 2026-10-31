"""Count accepted domain records rather than published snapshot size."""

from aelev_delivery.schema import create_count_tables

from alembic import op

revision = "20261007_0016"
down_revision = "20261006_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_count_tables(op.get_bind())


def downgrade() -> None:
    op.drop_table("delivery_incoming_count")
    op.drop_table("delivery_item_count")
