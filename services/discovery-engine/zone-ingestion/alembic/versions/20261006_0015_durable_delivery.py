"""Retain exact delivery bodies independently of Kafka retention."""

from aelev_delivery.schema import create_tables_v1
from sqlalchemy import MetaData, text

from alembic import op
from zone_ingestion.snapshot_export import tables_v1

revision = "20261006_0015"
down_revision = "20261003_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    create_tables_v1(connection)
    metadata = MetaData()
    tables_v1(metadata)
    metadata.create_all(connection)
    connection.execute(
        text(
            "INSERT INTO process_control(role) VALUES ('durable-delivery') "
            "ON CONFLICT DO NOTHING"
        )
    )


def downgrade() -> None:
    raise RuntimeError("Durable delivery evidence must be preserved")
