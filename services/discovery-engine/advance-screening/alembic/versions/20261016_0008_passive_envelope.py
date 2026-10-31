"""Pause this owner's roles without changing its jobs, evidence or outbox."""

from sqlalchemy import text

from alembic import op

revision = "20261016_0008"
down_revision = "20261016_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    owner = connection.execute(text("SELECT owner FROM stage_identity")).scalar_one()
    if owner != "advance-screening":
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    connection.execute(
        text("""
        UPDATE process_control SET desired_state='PAUSED',
            revision=revision+1, updated_at=now()
        WHERE desired_state <> 'PAUSED'
    """)
    )
    connection.execute(text("UPDATE stage_identity SET schema_version=6"))


def downgrade() -> None:
    raise RuntimeError("Passive activation guard must not be bypassed by rollback")
