"""Keep abstentions with the owner and preserve every new model assessment."""

from sqlalchemy import text

from advance_screening.schema import queue_metadata
from alembic import op

revision = "20261016_0010"
down_revision = "20261016_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "advance-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    connection.execute(
        text(
            "ALTER TABLE stage_job ADD COLUMN review_pending "
            "boolean NOT NULL DEFAULT false"
        )
    )
    metadata = queue_metadata(schema_version=8)
    metadata.tables["stage_assessment"].create(connection)
    metadata.tables["stage_operator_decision"].create(connection)
    connection.execute(
        text(
            "CREATE INDEX stage_job_review ON stage_job(created_at,job_id) "
            "WHERE review_pending"
        )
    )
    connection.execute(text("UPDATE stage_identity SET schema_version=8"))


def downgrade() -> None:
    raise RuntimeError("Operator history requires an explicit rollback plan")
