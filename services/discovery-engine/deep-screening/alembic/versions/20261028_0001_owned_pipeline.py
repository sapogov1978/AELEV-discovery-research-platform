"""Create the first owner-local Deep Screening pipeline."""

from __future__ import annotations

from sqlalchemy import inspect, text

from alembic import op

revision = "20261028_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    existing = set(inspect(connection).get_table_names()) - {"alembic_version"}
    if existing:
        raise RuntimeError("DSS_REFUSING_NONEMPTY_DATABASE")
    statements = [
        """CREATE TABLE deep_identity(
        owner text PRIMARY KEY,
        schema_version integer NOT NULL CHECK(schema_version=1))""",
        """CREATE TABLE deep_process_control(
        role text PRIMARY KEY CHECK(role IN ('consumer','worker','outbox')),
        desired_state text NOT NULL CHECK(desired_state IN ('PAUSED','RUNNING')),
        revision bigint NOT NULL DEFAULT 0 CHECK(revision>=0),
        updated_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE deep_process_command(
        command_id uuid PRIMARY KEY,
        role text NOT NULL REFERENCES deep_process_control(role),
        action text NOT NULL CHECK(action IN ('PAUSE','RESUME')),
        expected_revision bigint NOT NULL,
        resulting_revision bigint NOT NULL,
        actor_id text NOT NULL,
        rationale text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE deep_inbox(
        event_id text PRIMARY KEY,
        event_type text NOT NULL,
        payload_digest text NOT NULL,
        payload bytea NOT NULL,
        received_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE deep_acceptance(
        acceptance_id text PRIMARY KEY,
        site_id text NOT NULL,
        site_url text NOT NULL,
        policy_ref text NOT NULL,
        source_job_id text NOT NULL,
        frontier_id text NOT NULL,
        active boolean NOT NULL,
        accepted_at timestamptz NOT NULL DEFAULT now(),
        revoked_at timestamptz)""",
        """CREATE INDEX ix_deep_acceptance_site
        ON deep_acceptance(site_id,active)""",
        """CREATE TABLE deep_job(
        job_id text PRIMARY KEY,
        acceptance_id text NOT NULL UNIQUE REFERENCES deep_acceptance(acceptance_id),
        site_id text NOT NULL,
        state text NOT NULL CHECK(state IN
        ('PENDING','RETRY','RUNNING','REVIEW','COMPLETED','FAILED','CANCELLED')),
        attempt integer NOT NULL DEFAULT 0 CHECK(attempt>=0),
        worker_id text,
        lease_until timestamptz,
        decision text CHECK(decision IN ('SUITABLE','UNSUITABLE','REVIEW')),
        result jsonb,
        error_code text,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz,
        finished_at timestamptz,
        CHECK((state='RUNNING')=(worker_id IS NOT NULL AND lease_until IS NOT NULL)))
        """,
        """CREATE INDEX ix_deep_job_claim
        ON deep_job(state,created_at)""",
        """CREATE TABLE deep_package(
        package_id text PRIMARY KEY,
        package_version integer NOT NULL CHECK(package_version>0),
        site_id text NOT NULL,
        acceptance_id text NOT NULL REFERENCES deep_acceptance(acceptance_id),
        policy_ref text NOT NULL,
        content_digest text NOT NULL,
        payload bytea NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        revoked_at timestamptz,
        revocation_event_id text,
        UNIQUE(site_id,package_version),
        UNIQUE(content_digest))""",
        """CREATE TABLE deep_outbox(
        event_id text PRIMARY KEY,
        topic text NOT NULL,
        partition_key text NOT NULL,
        payload bytea NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        published_at timestamptz)""",
        """CREATE INDEX ix_deep_outbox_pending
        ON deep_outbox(created_at,event_id) WHERE published_at IS NULL""",
    ]
    for statement in statements:
        connection.execute(text(statement))
    connection.execute(text("INSERT INTO deep_identity VALUES('deep-screening',1)"))
    connection.execute(
        text(
            "INSERT INTO deep_process_control(role,desired_state) VALUES "
            "('consumer','RUNNING'),('worker','PAUSED'),('outbox','RUNNING')"
        )
    )


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
