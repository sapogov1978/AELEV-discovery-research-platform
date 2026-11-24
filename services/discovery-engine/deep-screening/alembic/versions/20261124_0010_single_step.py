"""Audit a single ordinary automatic job while the worker remains paused."""

from sqlalchemy import text

from alembic import op

revision = "20261124_0010"
down_revision = "20261111_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 9):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    connection.execute(
        text("""
        CREATE TABLE deep_single_step(
            request_id uuid PRIMARY KEY,
            job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
            actor varchar(240) NOT NULL,
            rationale text NOT NULL CHECK(length(btrim(rationale)) BETWEEN 1 AND 1000),
            request_digest varchar(71) NOT NULL,
            state varchar(16) NOT NULL
                CHECK(state IN ('RUNNING','COMPLETED','INCOMPLETE')),
            result jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz
        )
    """)
    )
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=10"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=10)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("Single-step audit history must not be deleted")
