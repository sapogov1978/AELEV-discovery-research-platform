"""Owner-local receipt journal and immutable replay archive."""

from aelev_delivery.schema import create_tables_v1
from sqlalchemy import text

from alembic import op

revision = "20261006_0003"
down_revision = "20261005_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "candidate-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    create_tables_v1(connection)
    connection.execute(
        text("ALTER TABLE stage_outbox ADD COLUMN created_at timestamptz")
    )
    connection.execute(
        text(
            "UPDATE stage_outbox SET created_at="
            "(convert_from(payload,'UTF8')::jsonb->>'time')::timestamptz"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE stage_outbox ALTER COLUMN created_at SET NOT NULL, "
            "ALTER COLUMN created_at SET DEFAULT now()"
        )
    )
    connection.execute(
        text("CREATE INDEX ix_stage_outbox_created_at ON stage_outbox(created_at)")
    )
    connection.execute(
        text(
            "INSERT INTO process_control(role) VALUES ('durable-delivery') ON "
            "CONFLICT DO NOTHING"
        )
    )
    connection.execute(text("UPDATE stage_identity SET schema_version=3"))


def downgrade() -> None:
    raise RuntimeError("Durable delivery must be preserved")
