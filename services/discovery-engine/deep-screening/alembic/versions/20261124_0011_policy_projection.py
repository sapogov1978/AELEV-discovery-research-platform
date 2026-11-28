"""Retain exact PMS thematic context without changing jobs or old publications."""

from sqlalchemy import text

from alembic import op

revision = "20261124_0011"
down_revision = "20261124_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one() != ("deep-screening", 10):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        """CREATE TABLE deep_policy_context(
            policy_ref varchar(71) PRIMARY KEY,
            publication_id text NOT NULL,
            snapshot_digest varchar(71) NOT NULL,
            subject_definition jsonb NOT NULL,
            snapshot jsonb NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE deep_policy_projection_inbox(
            event_id text PRIMARY KEY,
            policy_ref varchar(71) NOT NULL REFERENCES deep_policy_context(policy_ref),
            payload_digest varchar(71) NOT NULL,
            payload bytea NOT NULL CHECK(octet_length(payload)<=1048576),
            topic text NOT NULL CHECK(topic IN (
                'policy.published.v3','policy.published.v4')),
            kafka_partition integer NOT NULL CHECK(kafka_partition>=0),
            kafka_offset bigint NOT NULL CHECK(kafka_offset>=0),
            recorded_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE deep_policy_context_conflict(
            policy_ref varchar(71) NOT NULL,
            event_id text NOT NULL,
            payload_digest varchar(71) NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(policy_ref,event_id,payload_digest))""",
        """CREATE FUNCTION deep_policy_projection_immutable() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'DSS_POLICY_PROJECTION_IMMUTABLE'; END $$""",
        *[
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION deep_policy_projection_immutable()"
            for table in (
                "deep_policy_context",
                "deep_policy_projection_inbox",
                "deep_policy_context_conflict",
            )
        ],
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=11",
        "ALTER TABLE deep_identity ADD CONSTRAINT deep_identity_schema_version_check "
        "CHECK(schema_version=11)",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
