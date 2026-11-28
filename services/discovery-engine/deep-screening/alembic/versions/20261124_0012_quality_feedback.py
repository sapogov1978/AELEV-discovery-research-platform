"""Append-only owner quality examples and opt-in publication acceptance."""

from sqlalchemy import text

from alembic import op

revision = "20261124_0012"
down_revision = "20261124_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 11):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    connection.execute(text("""
        CREATE TABLE deep_quality_feedback(
            feedback_id uuid PRIMARY KEY,
            case_id uuid NOT NULL,
            revision bigint NOT NULL CHECK(revision>0),
            policy_ref varchar(71) NOT NULL,
            job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
            action varchar(8) NOT NULL CHECK(action IN ('APPROVE','REVOKE')),
            record jsonb NOT NULL,
            command_id uuid NOT NULL UNIQUE,
            request_digest varchar(71) NOT NULL,
            response jsonb NOT NULL,
            actor_id varchar(240) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(case_id,revision)
        )
    """))
    connection.execute(
        text(
            "CREATE INDEX deep_quality_feedback_policy "
            "ON deep_quality_feedback(policy_ref,case_id,revision DESC)"
        )
    )
    connection.execute(text("""
        CREATE FUNCTION deep_quality_feedback_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'quality feedback history is immutable';
        END; $$
    """))
    connection.execute(
        text(
            "CREATE TRIGGER deep_quality_feedback_immutable BEFORE UPDATE OR DELETE "
            "ON deep_quality_feedback FOR EACH ROW "
            "EXECUTE FUNCTION deep_quality_feedback_immutable()"
        )
    )
    connection.execute(text("""
        CREATE TABLE deep_publication_review(
            review_id uuid PRIMARY KEY,
            step_request_id uuid NOT NULL UNIQUE
                REFERENCES deep_single_step(request_id),
            job_id varchar(160) NOT NULL REFERENCES deep_job(job_id),
            state varchar(24) NOT NULL CHECK(state IN
                ('AWAITING_RESULT','PENDING','APPROVED','REJECTED','NOT_REQUIRED')),
            package_id varchar(160) REFERENCES deep_package(package_id),
            event_id text REFERENCES deep_outbox(event_id),
            payload_digest varchar(71),
            actor_id varchar(240) NOT NULL,
            rationale text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            decided_at timestamptz,
            UNIQUE(event_id)
        )
    """))
    connection.execute(
        text(
            "CREATE INDEX deep_publication_review_job "
            "ON deep_publication_review(job_id,state)"
        )
    )
    connection.execute(text("""
        CREATE TABLE deep_publication_review_command(
            command_id uuid PRIMARY KEY,
            review_id uuid NOT NULL REFERENCES deep_publication_review(review_id),
            request_digest varchar(71) NOT NULL,
            action varchar(16) NOT NULL CHECK(action IN ('APPROVE','REJECT')),
            actor_id varchar(240) NOT NULL,
            rationale text NOT NULL,
            response jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """))
    connection.execute(
        text(
            "CREATE TRIGGER deep_publication_review_command_immutable "
            "BEFORE UPDATE OR DELETE ON deep_publication_review_command "
            "FOR EACH ROW EXECUTE FUNCTION deep_quality_feedback_immutable()"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE deep_identity "
            "DROP CONSTRAINT deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=12"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity "
            "ADD CONSTRAINT deep_identity_schema_version_check "
            "CHECK(schema_version=12)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("Quality review and feedback history must not be deleted")
