"""Persist scheduler runs, CZDS availability, and transient spool audit.

Revision ID: 20260913_0011
Revises: 20260910_0010
Create Date: 2026-09-13
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260913_0011"
down_revision = "20260910_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "czds_zone_availability",
        sa.Column("zone_name", sa.String(length=253), nullable=False),
        sa.Column("download_url", sa.Text(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["zone_name"], ["zone_catalog.zone_name"]),
        sa.PrimaryKeyConstraint("zone_name"),
    )
    op.create_index(
        "ix_czds_zone_availability_checked",
        "czds_zone_availability",
        ["last_checked_at"],
    )
    op.create_table(
        "zone_sync_run",
        sa.Column("run_id", sa.String(length=160), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("next_scheduled_at", sa.DateTime(timezone=True)),
        sa.Column("result_count", sa.Integer()),
        sa.Column("error_code", sa.String(length=128)),
        sa.Column("error_detail", sa.Text()),
        sa.CheckConstraint(
            "operation IN ('IANA_CATALOGUE_SYNC', 'CZDS_ACCESS_SYNC')",
            name="ck_zone_sync_run_operation",
        ),
        sa.CheckConstraint(
            "state IN ('RUNNING', 'SUCCEEDED', 'FAILED')",
            name="ck_zone_sync_run_state",
        ),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index("ix_zone_sync_run_started", "zone_sync_run", ["started_at"])
    op.add_column(
        "zone_revision", sa.Column("download_expected_bytes", sa.BigInteger())
    )
    op.add_column(
        "zone_revision",
        sa.Column(
            "downloaded_bytes",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "zone_revision", sa.Column("download_started_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "zone_revision", sa.Column("transient_deleted_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "zone_revision", sa.Column("transient_deleted_bytes", sa.BigInteger())
    )
    op.add_column(
        "zone_revision", sa.Column("transient_delete_reason", sa.String(length=128))
    )
    op.drop_index("uq_zone_provider_revision_non_cancelled", table_name="zone_revision")
    op.create_index(
        "uq_zone_provider_revision_non_terminal",
        "zone_revision",
        ["zone_name", "provider_revision"],
        unique=True,
        postgresql_where=sa.text("state NOT IN ('CANCELLED', 'EXPIRED')"),
    )


def downgrade() -> None:
    op.drop_index("uq_zone_provider_revision_non_terminal", table_name="zone_revision")
    op.create_index(
        "uq_zone_provider_revision_non_cancelled",
        "zone_revision",
        ["zone_name", "provider_revision"],
        unique=True,
        postgresql_where=sa.text("state != 'CANCELLED'"),
    )
    op.drop_column("zone_revision", "transient_delete_reason")
    op.drop_column("zone_revision", "transient_deleted_bytes")
    op.drop_column("zone_revision", "transient_deleted_at")
    op.drop_column("zone_revision", "download_started_at")
    op.drop_column("zone_revision", "downloaded_bytes")
    op.drop_column("zone_revision", "download_expected_bytes")
    op.drop_index("ix_zone_sync_run_started", table_name="zone_sync_run")
    op.drop_table("zone_sync_run")
    op.drop_index(
        "ix_czds_zone_availability_checked",
        table_name="czds_zone_availability",
    )
    op.drop_table("czds_zone_availability")
