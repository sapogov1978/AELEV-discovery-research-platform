"""Add explicit discovery scope and durable operator decisions."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261028_0004"
down_revision = "20261028_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    identity = connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one()
    if identity != ("deep-screening", 3):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        "ALTER TABLE deep_acceptance ADD COLUMN admission_source text NOT NULL "
        "DEFAULT 'ADVANCE_SCREENING' CHECK(admission_source IN "
        "('ADVANCE_SCREENING','USER_DOMAIN_LIST'))",
        "ALTER TABLE deep_acceptance ADD COLUMN source_event_id text",
        "ALTER TABLE deep_acceptance ADD COLUMN source_reference_id text",
        "ALTER TABLE deep_acceptance ADD COLUMN override_previous_stages boolean "
        "NOT NULL DEFAULT false",
        "UPDATE deep_acceptance SET source_event_id=acceptance_id,"
        "source_reference_id=acceptance_id",
        "ALTER TABLE deep_acceptance ALTER COLUMN source_event_id SET NOT NULL",
        "ALTER TABLE deep_acceptance ALTER COLUMN source_reference_id SET NOT NULL",
        "ALTER TABLE deep_job ADD COLUMN revision bigint NOT NULL DEFAULT 0 "
        "CHECK(revision>=0)",
        "CREATE TABLE deep_scope_state(scope_id text PRIMARY KEY CHECK(scope_id="
        "'discovery'),scope_revision bigint NOT NULL CHECK(scope_revision>=0),"
        "mode text NOT NULL CHECK(mode IN ('INTERNET','USER_LIST',"
        "'INTERNET_AND_USER_LIST')),list_version bigint NOT NULL CHECK(list_version>0),"
        "list_digest text NOT NULL,list_entry_count bigint NOT NULL DEFAULT 0 "
        "CHECK(list_entry_count>=0),pending_revision bigint,pending_mode text CHECK("
        "pending_mode IS NULL OR pending_mode IN ('INTERNET','USER_LIST',"
        "'INTERNET_AND_USER_LIST')),pending_list_version bigint,pending_list_digest "
        "text,pending_entry_count bigint CHECK(pending_entry_count IS NULL OR "
        "pending_entry_count>=0),updated_at timestamptz NOT NULL DEFAULT now())",
        "INSERT INTO deep_scope_state(scope_id,scope_revision,mode,list_version,"
        "list_digest) VALUES('discovery',0,'INTERNET',1,'sha256:" + "0" * 64 + "')",
        "CREATE TABLE deep_operator_decision(decision_id text PRIMARY KEY,"
        "idempotency_key text NOT NULL UNIQUE,job_id text NOT NULL REFERENCES "
        "deep_job(job_id),expected_revision bigint NOT NULL,action text NOT NULL "
        "CHECK(action IN ('SUITABLE','UNSUITABLE')),reason text NOT NULL,comment "
        "text NOT NULL,request jsonb NOT NULL,request_digest text NOT NULL,response "
        "jsonb NOT NULL,actor_id text NOT NULL,created_at timestamptz NOT NULL "
        "DEFAULT now())",
        "CREATE INDEX ix_deep_operator_decision_job ON deep_operator_decision"
        "(job_id,created_at)",
    ]
    for statement in statements:
        connection.execute(text(statement))
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=4"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=4)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
