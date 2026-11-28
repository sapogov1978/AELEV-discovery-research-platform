"""Persist incremental owner research without rewriting compute history."""

from sqlalchemy import text

from alembic import op

revision = "20261126_0014"
down_revision = "20261126_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != (
        "deep-screening",
        13,
    ):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        """CREATE TABLE deep_research_session(
        session_id varchar(71) PRIMARY KEY,
        job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
        selection_source varchar(16) NOT NULL
          CHECK(selection_source IN ('MODEL','OPERATOR')),
        selection_id varchar(160),
        context_body bytea NOT NULL,context_digest varchar(71) NOT NULL CHECK(
          context_digest='sha256:'||encode(sha256(context_body),'hex')),
        cursor_body bytea NOT NULL,cursor_digest varchar(71) NOT NULL CHECK(
          cursor_digest='sha256:'||encode(sha256(cursor_body),'hex')),
        batch_ordinal integer NOT NULL CHECK(batch_ordinal>0),
        state varchar(16) NOT NULL DEFAULT 'ACTIVE'
          CHECK(state IN ('ACTIVE','COMPLETED','EXHAUSTED','SUPERSEDED')),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE NULLS NOT DISTINCT(job_id,selection_source,selection_id))""",
        """CREATE UNIQUE INDEX uq_deep_research_session_active
        ON deep_research_session(job_id) WHERE state='ACTIVE'""",
        """CREATE FUNCTION deep_research_session_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF TG_OP='DELETE' OR ROW(NEW.session_id,NEW.job_id,NEW.selection_source,
           NEW.selection_id,NEW.context_body,NEW.context_digest,
           NEW.created_at) IS DISTINCT FROM
           ROW(OLD.session_id,OLD.job_id,OLD.selection_source,OLD.selection_id,
             OLD.context_body,OLD.context_digest,OLD.created_at)
           OR (OLD.state IN ('COMPLETED','EXHAUSTED','SUPERSEDED')
             AND NEW IS DISTINCT FROM OLD) THEN
          RAISE EXCEPTION 'DSS_RESEARCH_CONTEXT_IMMUTABLE'; END IF;
        RETURN NEW; END $$""",
        """CREATE TRIGGER deep_research_session_frozen BEFORE UPDATE OR DELETE
        ON deep_research_session FOR EACH ROW
        EXECUTE FUNCTION deep_research_session_frozen()""",
        """CREATE TABLE deep_research_resource(
        session_id varchar(71) NOT NULL REFERENCES deep_research_session(session_id),
        kind varchar(16) NOT NULL CHECK(kind IN ('ROBOTS','DOCUMENT')),
        url text NOT NULL,snapshot_id varchar(71) NOT NULL
          REFERENCES deep_document_snapshot(snapshot_id),
        fetched_at timestamptz NOT NULL,
        PRIMARY KEY(session_id,kind,url))""",
        """CREATE FUNCTION deep_research_resource_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF TG_OP='DELETE' OR ROW(NEW.session_id,NEW.kind,NEW.url) IS DISTINCT FROM
           ROW(OLD.session_id,OLD.kind,OLD.url) OR
           (OLD.kind='DOCUMENT' AND NEW IS DISTINCT FROM OLD) OR
           (NEW IS DISTINCT FROM OLD AND NEW.fetched_at<OLD.fetched_at) THEN
          RAISE EXCEPTION 'DSS_RESEARCH_RESOURCE_IMMUTABLE'; END IF;
        RETURN NEW; END $$""",
        """CREATE TRIGGER deep_research_resource_frozen BEFORE UPDATE OR DELETE
        ON deep_research_resource FOR EACH ROW
        EXECUTE FUNCTION deep_research_resource_frozen()""",
        """CREATE TABLE deep_research_batch(
        session_id varchar(71) NOT NULL REFERENCES deep_research_session(session_id),
        job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
        batch_ordinal integer NOT NULL CHECK(batch_ordinal>0),
        attempt integer NOT NULL CHECK(attempt>0),
        input_body bytea NOT NULL CHECK(octet_length(input_body)<=1048576),
        input_digest varchar(71) NOT NULL CHECK(
          input_digest='sha256:'||encode(sha256(input_body),'hex')),
        state varchar(16) NOT NULL DEFAULT 'PREPARED'
          CHECK(state IN ('PREPARED','APPLIED','FINAL')),
        response_digest varchar(71),result_body bytea,
        result_digest varchar(71),next_attempt integer,
        created_at timestamptz NOT NULL DEFAULT now(),applied_at timestamptz,
        PRIMARY KEY(session_id,batch_ordinal,attempt),UNIQUE(job_id,attempt),
        CHECK((result_body IS NULL AND result_digest IS NULL) OR
          (result_body IS NOT NULL AND result_digest=
            'sha256:'||encode(sha256(result_body),'hex'))),
        CHECK((state='PREPARED' AND response_digest IS NULL AND result_body IS NULL
          AND next_attempt IS NULL AND applied_at IS NULL) OR
          (state IN ('APPLIED','FINAL') AND response_digest IS NOT NULL
           AND result_body IS NOT NULL AND applied_at IS NOT NULL)),
        CHECK((state='APPLIED' AND next_attempt IS NOT NULL AND
          next_attempt=attempt+1) OR
          (state IN ('PREPARED','FINAL') AND next_attempt IS NULL)))""",
        """CREATE UNIQUE INDEX uq_deep_research_batch_applied
        ON deep_research_batch(session_id,batch_ordinal)
        WHERE state IN ('APPLIED','FINAL')""",
        """CREATE FUNCTION deep_research_batch_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF TG_OP='DELETE' OR ROW(NEW.session_id,NEW.job_id,NEW.batch_ordinal,
           NEW.attempt,
           NEW.input_body,NEW.input_digest,NEW.created_at) IS DISTINCT FROM
           ROW(OLD.session_id,OLD.job_id,OLD.batch_ordinal,OLD.attempt,OLD.input_body,
             OLD.input_digest,OLD.created_at) OR
           (OLD.state IN ('APPLIED','FINAL') AND NEW IS DISTINCT FROM OLD) OR
           (NEW.state IS DISTINCT FROM OLD.state AND NOT
             (OLD.state='PREPARED' AND NEW.state IN ('APPLIED','FINAL'))) THEN
          RAISE EXCEPTION 'DSS_RESEARCH_BATCH_IMMUTABLE'; END IF;
        RETURN NEW; END $$""",
        """CREATE TRIGGER deep_research_batch_frozen BEFORE UPDATE OR DELETE
        ON deep_research_batch FOR EACH ROW
        EXECUTE FUNCTION deep_research_batch_frozen()""",
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=14",
        """ALTER TABLE deep_identity ADD CONSTRAINT
        deep_identity_schema_version_check CHECK(schema_version=14)""",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("Research checkpoints and source evidence must be retained")
