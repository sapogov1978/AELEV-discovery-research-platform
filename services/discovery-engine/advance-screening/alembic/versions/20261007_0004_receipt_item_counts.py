"""Owner-local, rebuildable record-unit delivery statistics."""

from aelev_delivery.schema import create_count_tables
from sqlalchemy import text

from alembic import op

revision = "20261007_0004"
down_revision = "20261006_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "candidate-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    create_count_tables(connection)
    connection.execute(text("UPDATE stage_identity SET schema_version=4"))


def downgrade() -> None:
    op.drop_table("delivery_incoming_count")
    op.drop_table("delivery_item_count")
    op.execute("UPDATE stage_identity SET schema_version=3")
