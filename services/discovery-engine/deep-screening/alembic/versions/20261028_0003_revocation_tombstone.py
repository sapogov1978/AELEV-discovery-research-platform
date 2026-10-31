"""Retain an acceptance revocation even when it arrives before acceptance."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261028_0003"
down_revision = "20261028_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    identity = connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one()
    if identity != ("deep-screening", 2):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    connection.execute(
        text(
            "CREATE TABLE deep_revocation("
            "acceptance_id text PRIMARY KEY,site_id text NOT NULL,"
            "event_id text NOT NULL UNIQUE,received_at timestamptz NOT NULL "
            "DEFAULT now())"
        )
    )
    connection.execute(
        text(
            "INSERT INTO deep_revocation(acceptance_id,site_id,event_id,received_at) "
            "SELECT convert_from(payload,'UTF8')::jsonb->'data'->>"
            "'acceptance_id',convert_from(payload,'UTF8')::jsonb->'data'->>"
            "'site_id',event_id,received_at FROM deep_inbox WHERE event_type="
            "'com.aelev.advance-screening-site-acceptance-revoked.v1' "
            "ON CONFLICT DO NOTHING"
        )
    )
    connection.execute(
        text(
            "UPDATE deep_acceptance a SET active=false,revoked_at=coalesce("
            "revoked_at,r.received_at) FROM deep_revocation r WHERE "
            "a.acceptance_id=r.acceptance_id"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=3"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=3)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
