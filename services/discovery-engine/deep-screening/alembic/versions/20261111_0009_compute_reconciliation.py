"""Audited owner reconciliation without resuming workers or rewriting dispatches."""

from sqlalchemy import text

from alembic import op

revision = "20261111_0009"
down_revision = "20261111_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 8):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        """ALTER TABLE deep_job ADD COLUMN failure_count integer
        NOT NULL DEFAULT 0 CHECK(failure_count>=0)""",
        """UPDATE deep_job SET failure_count=CASE WHEN state IN ('RETRY','FAILED')
        THEN attempt ELSE GREATEST(attempt-1,0) END""",
        """ALTER TABLE deep_compute_submission ADD COLUMN submission_id uuid
        NOT NULL DEFAULT gen_random_uuid() UNIQUE""",
        """CREATE FUNCTION deep_compute_submission_id_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF NEW.submission_id IS DISTINCT FROM OLD.submission_id THEN
            RAISE EXCEPTION 'DSS_COMPUTE_SUBMISSION_IMMUTABLE'; END IF;
        RETURN NEW; END $$""",
        """CREATE TRIGGER deep_compute_submission_id_immutable
        BEFORE UPDATE OF submission_id ON deep_compute_submission
        FOR EACH ROW EXECUTE FUNCTION deep_compute_submission_id_immutable()""",
        """CREATE INDEX ix_deep_compute_submission_history
        ON deep_compute_submission(recorded_at DESC,submission_id DESC)""",
        """CREATE INDEX ix_deep_compute_submission_pending
        ON deep_compute_submission(recorded_at DESC,submission_id DESC)
        WHERE state IN ('SENDING','RECEIVED','UNKNOWN')""",
        """CREATE TABLE deep_compute_reconciliation(
        command_id varchar(160) PRIMARY KEY,
        submission_id uuid NOT NULL UNIQUE
            REFERENCES deep_compute_submission(submission_id),
        action varchar(16) NOT NULL CHECK(action IN ('RETRY','ABANDON')),
        actor varchar(240) NOT NULL,
        rationale text NOT NULL CHECK(length(btrim(rationale)) BETWEEN 1 AND 1000),
        request_body bytea NOT NULL CHECK(octet_length(request_body)<=16384),
        request_digest varchar(71) NOT NULL CHECK(
            request_digest='sha256:'||encode(sha256(request_body),'hex')),
        response jsonb NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE FUNCTION deep_compute_reconciliation_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'DSS_COMPUTE_RECONCILIATION_IMMUTABLE'; END $$""",
        """CREATE TRIGGER deep_compute_reconciliation_immutable BEFORE UPDATE OR DELETE
        ON deep_compute_reconciliation FOR EACH ROW
        EXECUTE FUNCTION deep_compute_reconciliation_immutable()""",
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=9",
        """ALTER TABLE deep_identity ADD CONSTRAINT
        deep_identity_schema_version_check CHECK(schema_version=9)""",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("Compute reconciliation history must not be deleted")
