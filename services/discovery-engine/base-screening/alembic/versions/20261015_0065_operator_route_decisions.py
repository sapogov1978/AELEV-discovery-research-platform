"""Add auditable operator route decisions for exact screened pages."""

from alembic import op
from sqlalchemy import text

revision = "20261015_0065"
down_revision = "20261015_0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            ALTER TABLE frontier_operator_command
            ADD COLUMN IF NOT EXISTS basis_decision_id varchar(160),
            ADD COLUMN IF NOT EXISTS supersedes_command_id varchar(160)
        """)
    )
    connection.execute(
        text("""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_frontier_operator_command_basis_decision'
                ) THEN
                    ALTER TABLE frontier_operator_command
                    ADD CONSTRAINT fk_frontier_operator_command_basis_decision
                    FOREIGN KEY (basis_decision_id)
                    REFERENCES frontier_policy_decision(decision_id);
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_frontier_operator_command_supersedes'
                ) THEN
                    ALTER TABLE frontier_operator_command
                    ADD CONSTRAINT fk_frontier_operator_command_supersedes
                    FOREIGN KEY (supersedes_command_id)
                    REFERENCES frontier_operator_command(command_id);
                END IF;
            END $$
        """)
    )
    connection.execute(
        text("""
            ALTER TABLE frontier_operator_command
            DROP CONSTRAINT IF EXISTS ck_frontier_operator_command_type;
            ALTER TABLE frontier_operator_command
            ADD CONSTRAINT ck_frontier_operator_command_type
            CHECK (command_type IN ('RESCHEDULE','ACCEPT','REJECT'));
            ALTER TABLE frontier_operator_command
            DROP CONSTRAINT IF EXISTS ck_frontier_operator_command_reason;
            ALTER TABLE frontier_operator_command
            ADD CONSTRAINT ck_frontier_operator_command_reason
            CHECK (reason_code IN (
                'OPERATOR_RECHECK','POLICY_CHANGED','INCIDENT_RECOVERY',
                'TECHNICAL_RECOVERY','OPERATOR_ACCEPT','OPERATOR_REJECT'
            ));
            CREATE INDEX IF NOT EXISTS ix_frontier_operator_decision_latest
            ON frontier_operator_command (
                frontier_id, recorded_at DESC, command_id DESC
            ) WHERE command_type IN ('ACCEPT','REJECT')
        """)
    )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
