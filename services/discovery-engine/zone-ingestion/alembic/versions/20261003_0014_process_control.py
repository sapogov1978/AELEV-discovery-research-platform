"""Add owner-local process command history and cooperative execution barriers."""

from aelev_runtime.process_control import create_tables_v1

from alembic import op

revision = "20261003_0014"
down_revision = "20261003_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_tables_v1(
        op.get_bind(),
        (
            "iana-catalogue",
            "czds-access",
            "zone-acquisition",
            "zone-publication",
            "retention",
        ),
    )


def downgrade() -> None:
    for table in (
        "process_worker_snapshot",
        "process_control_command",
        "process_control",
    ):
        op.drop_table(table)
