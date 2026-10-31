"""Initial independently owned inbox, leased queue, outbox and controls."""

from sqlalchemy import inspect, text

from advance_screening.schema import queue_metadata
from alembic import op

revision = "20261005_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    existing = set(inspect(connection).get_table_names()) - {"alembic_version"}
    if existing:
        raise RuntimeError("REFUSING_NONEMPTY_STAGE_DATABASE")
    queue_metadata(schema_version=1).create_all(connection)
    connection.execute(
        text("INSERT INTO stage_identity VALUES (:owner, 1)"),
        {"owner": "candidate-screening"},
    )
    for role in ("consumer", "worker", "outbox"):
        connection.execute(
            text("INSERT INTO process_control(role) VALUES (:role)"), {"role": role}
        )


def downgrade() -> None:
    raise RuntimeError("Immutable evidence must not be deleted")
