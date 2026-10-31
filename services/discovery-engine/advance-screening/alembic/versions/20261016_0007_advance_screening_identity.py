"""Rename the owned stage identity without replacing its database."""

from sqlalchemy import text

from alembic import op

revision = "20261016_0007"
down_revision = "20261013_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    owner = connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
    if owner != "candidate-screening":
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    connection.execute(
        text(
            "UPDATE stage_identity SET owner='advance-screening' "
            "WHERE owner='candidate-screening'"
        )
    )


def downgrade() -> None:
    connection = op.get_bind()
    owner = connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
    if owner != "advance-screening":
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    connection.execute(
        text(
            "UPDATE stage_identity SET owner='candidate-screening' "
            "WHERE owner='advance-screening'"
        )
    )
