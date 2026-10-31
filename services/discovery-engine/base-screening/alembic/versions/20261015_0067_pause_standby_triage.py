"""Keep the always-present triage worker paused until an operator resumes it."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0067"
down_revision = "20261015_0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execute(
        text("""
            INSERT INTO process_control (role, desired_state)
            VALUES ('triage', 'PAUSED')
            ON CONFLICT (role) DO UPDATE
            SET desired_state = 'PAUSED',
                revision = process_control.revision + 1,
                updated_at = now()
            WHERE process_control.desired_state = 'RUNNING'
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
