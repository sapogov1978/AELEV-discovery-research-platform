"""Separate operator guidance from model-enriched packages."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261029_0005"
down_revision = "20261028_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    identity = connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one()
    if identity != ("deep-screening", 4):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        "ALTER TABLE deep_job DROP CONSTRAINT deep_job_state_check",
        "ALTER TABLE deep_job ADD CONSTRAINT deep_job_state_check CHECK(state IN "
        "('PENDING','ENRICHMENT_PENDING','RETRY','RUNNING','REVIEW','COMPLETED',"
        "'FAILED','CANCELLED'))",
        "CREATE TABLE deep_operator_guidance(guidance_id text PRIMARY KEY,"
        "decision_id text NOT NULL UNIQUE REFERENCES "
        "deep_operator_decision(decision_id),"
        "job_id text NOT NULL REFERENCES deep_job(job_id),guidance_version integer NOT "
        "NULL CHECK(guidance_version>0),payload jsonb NOT NULL,payload_digest text NOT "
        "NULL,created_at timestamptz NOT NULL DEFAULT now(),"
        "UNIQUE(job_id,guidance_version))",
        "CREATE INDEX ix_deep_operator_guidance_job ON deep_operator_guidance"
        "(job_id,guidance_version DESC)",
        "ALTER TABLE deep_package ADD COLUMN event_type text",
        "UPDATE deep_package SET event_type="
        "convert_from(payload,'UTF8')::jsonb->>'type'",
        "ALTER TABLE deep_package ALTER COLUMN event_type SET NOT NULL",
    ]
    for statement in statements:
        connection.execute(text(statement))
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=5"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=5)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
