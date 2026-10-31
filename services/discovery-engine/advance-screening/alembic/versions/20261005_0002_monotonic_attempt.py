"""Separate retry budget from the never-reset lease fencing counter."""

from sqlalchemy import Column, Integer, text

from alembic import op

revision = "20261005_0002"
down_revision = "20261005_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
        != "candidate-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    op.add_column(
        "stage_job",
        Column("failure_count", Integer(), nullable=False, server_default="0"),
    )
    connection.execute(
        text("""
        UPDATE stage_job SET failure_count=LEAST(attempt,3)
        WHERE state IN ('FAILED','RETRY') AND error_code<>'MODEL_REPLICA_PENDING';
        UPDATE stage_identity SET schema_version=2
    """)
    )


def downgrade() -> None:
    raise RuntimeError("Lease fencing and immutable evidence must be preserved")
