"""Add the owner-local delegation lifecycle guard projection."""

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

revision = "20261013_0006"
down_revision = "20261007_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    owner = connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
    if owner != "candidate-screening":
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    op.create_table(
        "domain_delegation_lifecycle",
        sa.Column("domain_name", sa.String(253), primary_key=True),
        sa.Column("zone_name", sa.String(253), nullable=False),
        sa.Column("delegation_generation", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("zone_revision_id", sa.String(160), nullable=False),
        sa.Column("event_id", sa.String(160), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("delegation_generation > 0"),
        sa.CheckConstraint("state IN ('ACTIVE','REMOVED')"),
    )
    connection.execute(text("UPDATE stage_identity SET schema_version=5"))


def downgrade() -> None:
    op.drop_table("domain_delegation_lifecycle")
    op.execute("UPDATE stage_identity SET schema_version=4")
