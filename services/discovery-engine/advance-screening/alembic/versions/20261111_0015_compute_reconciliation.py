"""Audited owner reconciliation without resuming workers or rewriting dispatches."""

from sqlalchemy import text

from alembic import op

revision = "20261111_0015"
down_revision = "20261111_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM stage_identity")
    ).one() != ("advance-screening", 12):
        raise RuntimeError("REFUSING_FOREIGN_STAGE_DATABASE")
    statements = [
        """ALTER TABLE stage_compute_submission ADD COLUMN submission_id uuid
        NOT NULL DEFAULT gen_random_uuid() UNIQUE""",
        """CREATE FUNCTION stage_compute_submission_id_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF NEW.submission_id IS DISTINCT FROM OLD.submission_id THEN
            RAISE EXCEPTION 'ASC_COMPUTE_SUBMISSION_IMMUTABLE'; END IF;
        RETURN NEW; END $$""",
        """CREATE TRIGGER stage_compute_submission_id_immutable
        BEFORE UPDATE OF submission_id ON stage_compute_submission
        FOR EACH ROW EXECUTE FUNCTION stage_compute_submission_id_immutable()""",
        """CREATE INDEX ix_stage_compute_submission_history
        ON stage_compute_submission(recorded_at DESC,submission_id DESC)""",
        """CREATE INDEX ix_stage_compute_submission_pending
        ON stage_compute_submission(recorded_at DESC,submission_id DESC)
        WHERE state IN ('SENDING','RECEIVED','UNKNOWN')""",
        """CREATE TABLE stage_compute_reconciliation(
        command_id varchar(160) PRIMARY KEY,
        submission_id uuid NOT NULL UNIQUE
            REFERENCES stage_compute_submission(submission_id),
        action varchar(16) NOT NULL CHECK(action IN ('RETRY','ABANDON')),
        actor varchar(240) NOT NULL,
        rationale text NOT NULL CHECK(length(btrim(rationale)) BETWEEN 1 AND 1000),
        request_body bytea NOT NULL CHECK(octet_length(request_body)<=16384),
        request_digest varchar(71) NOT NULL CHECK(
            request_digest='sha256:'||encode(sha256(request_body),'hex')),
        response jsonb NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE FUNCTION stage_compute_reconciliation_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'ASC_COMPUTE_RECONCILIATION_IMMUTABLE'; END $$""",
        """CREATE TRIGGER stage_compute_reconciliation_immutable BEFORE UPDATE OR DELETE
        ON stage_compute_reconciliation FOR EACH ROW
        EXECUTE FUNCTION stage_compute_reconciliation_immutable()""",
        "UPDATE stage_identity SET schema_version=13",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("Compute reconciliation history must not be deleted")
