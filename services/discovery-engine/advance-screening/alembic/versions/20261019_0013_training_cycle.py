"""Durable owner learning phases and exact active release; no implicit resume."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261019_0013"
down_revision = "20261018_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(sa.text("SELECT owner FROM stage_identity")).scalar_one()
        != "advance-screening"
    ):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    op.create_table(
        "stage_training_cycle",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("plan", JSONB, nullable=False),
        sa.Column("plan_digest", sa.String(71), nullable=False),
        sa.Column("checkpoint", JSONB, nullable=False),
        sa.Column("operator_revision", sa.BigInteger, nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_table(
        "stage_model_selection",
        sa.Column("slot", sa.Integer, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("release", JSONB, nullable=False),
        sa.Column("digest", sa.String(71), nullable=False),
        sa.Column("previous_release", JSONB, nullable=False),
        sa.Column(
            "selected_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("slot=1", name="stage_model_selection_singleton"),
    )
    connection.execute(sa.text("UPDATE stage_identity SET schema_version=11"))


def downgrade() -> None:
    raise RuntimeError(
        "Learning phases and model history require a forward-compatible rollback"
    )
