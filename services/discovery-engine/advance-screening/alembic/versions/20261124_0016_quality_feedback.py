"""Append-only owner quality examples."""

from sqlalchemy import text

from alembic import op

revision = "20261124_0016"
down_revision = "20261111_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM stage_identity")
    ).one() != ("advance-screening", 13):
        raise RuntimeError("ASC_REFUSING_FOREIGN_DATABASE")
    connection.execute(text("""
        CREATE TABLE stage_quality_feedback(
            feedback_id uuid PRIMARY KEY,
            case_id uuid NOT NULL,
            revision bigint NOT NULL CHECK(revision>0),
            policy_ref varchar(71) NOT NULL,
            job_id varchar(160) NOT NULL REFERENCES stage_job(job_id),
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
            "CREATE INDEX stage_quality_feedback_policy "
            "ON stage_quality_feedback(policy_ref,case_id,revision DESC)"
        )
    )
    connection.execute(text("""
        CREATE FUNCTION stage_quality_feedback_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'quality feedback history is immutable';
        END; $$
    """))
    connection.execute(
        text(
            "CREATE TRIGGER stage_quality_feedback_immutable BEFORE UPDATE OR DELETE "
            "ON stage_quality_feedback FOR EACH ROW "
            "EXECUTE FUNCTION stage_quality_feedback_immutable()"
        )
    )

    connection.execute(text("UPDATE stage_identity SET schema_version=14"))


def downgrade() -> None:
    raise RuntimeError("Quality review and feedback history must not be deleted")
