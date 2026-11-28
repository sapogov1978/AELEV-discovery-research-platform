"""Retain explicit PMS context for exact bounded USER steps without job rewrites."""

from sqlalchemy import text

from alembic import op

revision = "20261126_0013"
down_revision = "20261124_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 12):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        """CREATE TABLE deep_user_policy_binding(
            job_id varchar(160) PRIMARY KEY REFERENCES deep_job(job_id),
            acceptance_id varchar(160) NOT NULL
                REFERENCES deep_acceptance(acceptance_id),
            target_id varchar(71) NOT NULL,
            target_url text NOT NULL,
            source_scope_ref varchar(71) NOT NULL,
            policy_ref varchar(71) NOT NULL REFERENCES deep_policy_context(policy_ref),
            publication_id text NOT NULL,
            snapshot_digest varchar(71) NOT NULL,
            binding_digest varchar(71) NOT NULL,
            created_by_request_id uuid NOT NULL REFERENCES deep_single_step(request_id),
            actor_id varchar(240) NOT NULL CHECK(length(btrim(actor_id))>0),
            rationale text NOT NULL CHECK(length(btrim(rationale)) BETWEEN 1 AND 1000),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(job_id,binding_digest))""",
        """CREATE TABLE deep_user_policy_step(
            request_id uuid PRIMARY KEY REFERENCES deep_single_step(request_id),
            job_id varchar(160) NOT NULL,
            binding_digest varchar(71) NOT NULL,
            request_digest varchar(71) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY(job_id,binding_digest)
                REFERENCES deep_user_policy_binding(job_id,binding_digest))""",
        """CREATE FUNCTION deep_user_policy_binding_immutable() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'DSS_USER_POLICY_BINDING_IMMUTABLE'; END $$""",
        *[
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION deep_user_policy_binding_immutable()"
            for table in ("deep_user_policy_binding", "deep_user_policy_step")
        ],
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=13",
        "ALTER TABLE deep_identity ADD CONSTRAINT deep_identity_schema_version_check "
        "CHECK(schema_version=13)",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
