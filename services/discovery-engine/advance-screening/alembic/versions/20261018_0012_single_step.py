"""Audit single-site runs without enabling the general worker."""

from sqlalchemy import text

from alembic import op

revision = "20261018_0012"
down_revision = "20261016_0011"
branch_labels = depends_on = None


def upgrade() -> None:
    op.get_bind().execute(
        text("""
        CREATE TABLE stage_site_snapshot (
            snapshot_id varchar(71) PRIMARY KEY,
            job_id varchar(160) NOT NULL,
            attempt integer NOT NULL,
            url text NOT NULL,
            status integer NOT NULL,
            headers jsonb NOT NULL,
            body bytea NOT NULL,
            body_digest varchar(71) NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE FUNCTION aelev_asc_snapshot_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'ASC_SITE_SNAPSHOT_IMMUTABLE';
        END $$;
        CREATE TRIGGER aelev_asc_snapshot_immutable
        BEFORE UPDATE OR DELETE ON stage_site_snapshot
        FOR EACH ROW EXECUTE FUNCTION aelev_asc_snapshot_immutable();
        CREATE TABLE stage_single_step (
            request_id varchar(36) PRIMARY KEY,
            actor text NOT NULL,
            state varchar(16) NOT NULL,
            job_id varchar(160),
            model_digest varchar(71) NOT NULL,
            lease_until timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            error_code varchar(128)
        );
        CREATE FUNCTION aelev_asc_step_blocks_resume() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.role='worker' AND NEW.desired_state='RUNNING' AND EXISTS (
                SELECT 1 FROM stage_single_step WHERE state='RUNNING'
                  AND lease_until>=now()
            ) THEN RAISE EXCEPTION 'ASC_SINGLE_STEP_ACTIVE'; END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER aelev_asc_step_blocks_resume
        BEFORE UPDATE OF desired_state ON process_control
        FOR EACH ROW EXECUTE FUNCTION aelev_asc_step_blocks_resume();
        UPDATE stage_identity SET schema_version=10;
    """)
    )


def downgrade() -> None:
    raise RuntimeError("Single-step audit cannot be discarded")
