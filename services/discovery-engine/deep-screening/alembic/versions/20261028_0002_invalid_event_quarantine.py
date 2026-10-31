"""Retain invalid input before committing its Kafka offset."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261028_0002"
down_revision = "20261028_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if (
        connection.execute(text("SELECT owner FROM deep_identity")).scalar_one()
        != "deep-screening"
    ):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    connection.execute(
        text(
            "CREATE TABLE deep_quarantine(payload_digest text PRIMARY KEY,"
            "payload bytea NOT NULL,reason text NOT NULL,occurrences bigint NOT NULL "
            "DEFAULT 1 CHECK(occurrences>0),first_seen_at timestamptz NOT NULL "
            "DEFAULT now(),last_seen_at timestamptz NOT NULL DEFAULT now())"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE deep_identity DROP CONSTRAINT "
            "deep_identity_schema_version_check"
        )
    )
    connection.execute(text("UPDATE deep_identity SET schema_version=2"))
    connection.execute(
        text(
            "ALTER TABLE deep_identity ADD CONSTRAINT "
            "deep_identity_schema_version_check CHECK(schema_version=2)"
        )
    )


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
