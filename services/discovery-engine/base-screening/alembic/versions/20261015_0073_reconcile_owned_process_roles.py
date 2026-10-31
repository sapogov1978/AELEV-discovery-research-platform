"""Keep only process roles currently owned by Base Screening."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0073"
down_revision = "20261015_0072"
branch_labels = None
depends_on = None

_OWNED_ROLES = (
    "durable-delivery",
    "snapshot-recovery",
    "triage",
    "outbox",
    "delta-consumer",
)


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            DELETE FROM process_control_command
            WHERE role NOT IN (
                'durable-delivery', 'snapshot-recovery', 'triage',
                'outbox', 'delta-consumer'
            )
        """)
    )
    connection.execute(
        text("""
            DELETE FROM process_worker_snapshot
            WHERE role NOT IN (
                'durable-delivery', 'snapshot-recovery', 'triage',
                'outbox', 'delta-consumer'
            )
        """)
    )
    connection.execute(
        text("""
            DELETE FROM process_control
            WHERE role NOT IN (
                'durable-delivery', 'snapshot-recovery', 'triage',
                'outbox', 'delta-consumer'
            )
        """)
    )
    connection.execute(
        text("""
            INSERT INTO process_control(role, desired_state)
            VALUES
                ('durable-delivery', 'RUNNING'),
                ('snapshot-recovery', 'RUNNING'),
                ('triage', 'PAUSED'),
                ('outbox', 'RUNNING'),
                ('delta-consumer', 'RUNNING')
            ON CONFLICT (role) DO NOTHING
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Retired process roles cannot be restored")
