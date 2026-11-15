"""Retain owner research bytes without rewriting jobs, decisions or delivery."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261111_0007"
down_revision = "20261029_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 6):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        """CREATE TABLE deep_document_snapshot(
        snapshot_id text PRIMARY KEY,
        job_id text NOT NULL REFERENCES deep_job(job_id),
        attempt integer NOT NULL CHECK(attempt>0),
        target_id text NOT NULL,
        kind text NOT NULL CHECK(kind IN ('ROBOTS','DOCUMENT')),
        url text NOT NULL,
        status integer NOT NULL CHECK(status BETWEEN 100 AND 599),
        headers jsonb NOT NULL,
        content_type text NOT NULL,
        body bytea NOT NULL CHECK(octet_length(body)<=524288),
        body_digest text NOT NULL CHECK(
            body_digest='sha256:'||encode(sha256(body),'hex')),
        projection jsonb NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE INDEX ix_deep_document_job_attempt
        ON deep_document_snapshot(job_id,attempt)""",
        """CREATE FUNCTION deep_document_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'DSS_DOCUMENT_SNAPSHOT_IMMUTABLE'; END $$""",
        """CREATE TRIGGER deep_document_immutable BEFORE UPDATE OR DELETE
        ON deep_document_snapshot FOR EACH ROW
        EXECUTE FUNCTION deep_document_immutable()""",
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=7",
        """ALTER TABLE deep_identity
        ADD CONSTRAINT deep_identity_schema_version_check CHECK(schema_version=7)""",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
