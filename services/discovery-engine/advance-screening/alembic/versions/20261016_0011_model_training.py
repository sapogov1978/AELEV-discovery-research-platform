"""Owned manual training journal; no activation or replacement of a model."""

from sqlalchemy import text

from advance_screening.schema import queue_metadata
from alembic import op

revision = "20261016_0011"
down_revision = "20261016_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "advance-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    metadata = queue_metadata(schema_version=9)
    metadata.tables["stage_training_job"].create(connection)
    metadata.tables["stage_training_artifact"].create(connection)
    connection.execute(
        text(
            "CREATE UNIQUE INDEX stage_training_one_active "
            "ON stage_training_job((true)) WHERE state IN ('PENDING','RUNNING')"
        )
    )
    connection.execute(
        text("ALTER TABLE stage_runtime_status ADD COLUMN model_info jsonb")
    )
    connection.execute(text("UPDATE stage_identity SET schema_version=9"))


def downgrade() -> None:
    raise RuntimeError("Training history requires an explicit rollback plan")
