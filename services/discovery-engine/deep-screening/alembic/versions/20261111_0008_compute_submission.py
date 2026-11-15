"""Fence possible opaque dispatches without rewriting queues or prior history."""

from sqlalchemy import text

from alembic import op

revision = "20261111_0008"
down_revision = "20261111_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 7):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    connection.execute(
        text("""
        CREATE TABLE deep_compute_submission(
            job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
            attempt integer NOT NULL CHECK(attempt>0),
            worker_id varchar(255) NOT NULL,request_id varchar(256) NOT NULL,
            release_digest varchar(71) NOT NULL,
            request_body bytea NOT NULL CHECK(octet_length(request_body)<=1048576),
            request_digest varchar(71) NOT NULL CHECK(
                request_digest='sha256:'||encode(sha256(request_body),'hex')),
            state varchar(24) NOT NULL CHECK(state IN
                ('SENDING','RECEIVED','UNKNOWN','COMPLETED','NOT_SENT','RECONCILED')),
            response_body bytea CHECK(octet_length(response_body)<=1048576),
            response_digest varchar(71),code varchar(120),
            recorded_at timestamptz NOT NULL DEFAULT now(),
            received_at timestamptz,completed_at timestamptz,
            PRIMARY KEY(job_id,attempt),
            CHECK((response_body IS NULL AND response_digest IS NULL) OR
                (response_body IS NOT NULL AND response_digest IS NOT NULL AND
                 response_digest='sha256:'||encode(sha256(response_body),'hex'))))
    """)
    )
    connection.execute(
        text("""
        CREATE FUNCTION deep_compute_submission_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'DSS_COMPUTE_SUBMISSION_IMMUTABLE';
            END IF;
            IF ROW(NEW.job_id,NEW.attempt,NEW.worker_id,NEW.request_id,
                   NEW.release_digest,NEW.request_body,NEW.request_digest,
                   NEW.recorded_at) IS DISTINCT FROM
               ROW(OLD.job_id,OLD.attempt,OLD.worker_id,OLD.request_id,
                   OLD.release_digest,OLD.request_body,OLD.request_digest,
                   OLD.recorded_at) OR
               (OLD.response_body IS NOT NULL AND
                ROW(NEW.response_body,NEW.response_digest,NEW.received_at)
                IS DISTINCT FROM
                ROW(OLD.response_body,OLD.response_digest,OLD.received_at)) OR
               (OLD.state IN ('COMPLETED','NOT_SENT','RECONCILED')
                AND NEW IS DISTINCT FROM OLD) THEN
                RAISE EXCEPTION 'DSS_COMPUTE_SUBMISSION_IMMUTABLE';
            END IF;
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='SENDING' AND NEW.state IN
                    ('RECEIVED','UNKNOWN','NOT_SENT','RECONCILED')) OR
                (OLD.state='RECEIVED' AND NEW.state IN
                    ('UNKNOWN','COMPLETED','RECONCILED')) OR
                (OLD.state='UNKNOWN' AND NEW.state IN ('RECEIVED','RECONCILED'))
            ) THEN RAISE EXCEPTION 'DSS_COMPUTE_SUBMISSION_TRANSITION_INVALID';
            END IF;
            RETURN NEW;
        END $$
    """)
    )
    connection.execute(
        text("""
        CREATE TRIGGER deep_compute_submission_immutable BEFORE UPDATE OR DELETE
        ON deep_compute_submission FOR EACH ROW
        EXECUTE FUNCTION deep_compute_submission_immutable()
    """)
    )
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=8"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=8)"
        )
    )


def downgrade() -> None:
    raise RuntimeError(
        "Compute submission history requires a forward-compatible rollback"
    )
