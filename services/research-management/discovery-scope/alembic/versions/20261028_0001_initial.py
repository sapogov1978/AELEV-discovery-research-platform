"""Create canonical Discovery Scope state and transactional outbox."""

from sqlalchemy import text

from alembic import op

revision = "20261028_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    statements = [
        "CREATE TABLE scope_identity(owner text PRIMARY KEY CHECK(owner="
        "'discovery-scope'),schema_version integer NOT NULL CHECK(schema_version=1))",
        "INSERT INTO scope_identity(owner,schema_version) VALUES('discovery-scope',1)",
        "CREATE TABLE scope_state(scope_id text PRIMARY KEY CHECK(scope_id="
        "'discovery'),scope_revision bigint NOT NULL CHECK(scope_revision>=0),mode "
        "text NOT NULL CHECK(mode IN ('INTERNET','USER_LIST',"
        "'INTERNET_AND_USER_LIST')),list_version bigint NOT NULL CHECK(list_version>0),"
        "list_digest text NOT NULL,updated_at timestamptz NOT NULL DEFAULT now())",
        "INSERT INTO scope_state(scope_id,scope_revision,mode,list_version,"
        "list_digest) "
        "VALUES('discovery',0,'INTERNET',1,'sha256:"
        + __import__("hashlib").sha256(b"[]").hexdigest()
        + "')",
        "CREATE TABLE scope_list_entry(admission_id text PRIMARY KEY,entry_id text NOT "
        "NULL,list_version bigint NOT NULL,list_digest text NOT NULL,site_id text NOT "
        "NULL,site_url text NOT NULL,active boolean NOT NULL,created_at "
        "timestamptz NOT "
        "NULL DEFAULT now(),revoked_at timestamptz,UNIQUE(list_version,site_id))",
        "CREATE UNIQUE INDEX uq_scope_list_entry_active_site ON "
        "scope_list_entry(site_id) "
        "WHERE active",
        "CREATE TABLE scope_command(actor_id text NOT NULL,idempotency_key text NOT "
        "NULL,request_digest text NOT NULL,request jsonb NOT NULL,response jsonb NOT "
        "NULL,created_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(actor_id,"
        "idempotency_key))",
        "CREATE TABLE scope_outbox(event_id text PRIMARY KEY,topic text NOT NULL,"
        "partition_key text NOT NULL,payload bytea NOT NULL,created_at timestamptz NOT "
        "NULL DEFAULT now(),published_at timestamptz)",
        "CREATE INDEX ix_scope_outbox_pending ON scope_outbox(created_at,event_id) "
        "WHERE published_at IS NULL",
        "CREATE TABLE scope_process_heartbeat(role text PRIMARY KEY CHECK(role IN "
        "('outbox')),observed_at timestamptz NOT NULL DEFAULT now())",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSC_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
