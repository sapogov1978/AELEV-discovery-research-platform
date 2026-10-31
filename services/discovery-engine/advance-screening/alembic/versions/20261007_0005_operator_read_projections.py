"""Add an owner-local delivery read model without changing queue protocol."""

from aelev_delivery.read_projection import create_projection_tables
from sqlalchemy import text

from alembic import op

revision = "20261007_0005"
down_revision = "20261007_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "candidate-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    create_projection_tables(connection)


def downgrade() -> None:
    op.drop_table("operator_read_cache")
    op.drop_table("operator_read_snapshot")
