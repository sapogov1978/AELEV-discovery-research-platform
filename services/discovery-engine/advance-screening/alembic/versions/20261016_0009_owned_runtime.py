"""Add role presence without activating processing or deleting queue history."""

from sqlalchemy import text

from alembic import op

revision = "20261016_0009"
down_revision = "20261016_0008"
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
        text("""
        CREATE TABLE stage_runtime_status (
            role varchar(64) NOT NULL, worker_id varchar(255) NOT NULL,
            heartbeat_at timestamptz NOT NULL DEFAULT now(),
            blocker varchar(128), model_ref text,
            PRIMARY KEY(role,worker_id))
    """)
    )
    connection.execute(
        text(
            """
                CREATE INDEX stage_job_claim ON
                stage_job(available_at,created_at,job_id) WHERE stage='SCREENING' AND
                state IN ('PENDING','RETRY','RUNNING')
            """
        )
    )
    # Supporting processes are explicitly activated by deployment/operator
    # commands, not by a schema upgrade. Inference remains PAUSED.
    connection.execute(text("UPDATE stage_identity SET schema_version=7"))
    connection.execute(text("ALTER TABLE stage_outbox ADD COLUMN job_id varchar(160)"))
    connection.execute(text("CREATE INDEX stage_outbox_job ON stage_outbox(job_id)"))


def downgrade() -> None:
    raise RuntimeError("Owned runtime migration requires an explicit rollback plan")
