"""Add durable acquisition requests and revision run control.

Revision ID: 20260901_0006
Revises: 20260901_0005
Create Date: 2026-09-01
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260901_0006"
down_revision = "20260901_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "zone_access_grant", sa.Column("last_verified_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "zone_access_grant",
        sa.Column("last_verification_status", sa.String(length=32)),
    )
    op.add_column(
        "zone_revision",
        sa.Column(
            "desired_state",
            sa.String(length=32),
            nullable=False,
            server_default="RUNNING",
        ),
    )
    op.add_column("zone_revision", sa.Column("resume_state", sa.String(length=32)))
    op.add_column("zone_revision", sa.Column("control_reason", sa.Text()))
    op.add_column("zone_revision", sa.Column("control_actor", sa.String(length=255)))
    op.add_column(
        "zone_revision",
        sa.Column("control_updated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "zone_acquisition_request",
        sa.Column("request_id", sa.String(length=160), primary_key=True),
        sa.Column(
            "zone_name",
            sa.String(length=253),
            sa.ForeignKey("zone_catalog.zone_name"),
            nullable=False,
        ),
        sa.Column("request_kind", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("requested_by", sa.String(length=255), nullable=False),
        sa.Column("operator_comment", sa.Text()),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "revision_id",
            sa.String(length=160),
            sa.ForeignKey("zone_revision.revision_id"),
        ),
        sa.Column("result_code", sa.String(length=128)),
        sa.Column("result_detail", sa.Text()),
    )
    op.create_index(
        "ix_zone_acquisition_request_pending",
        "zone_acquisition_request",
        ["state", "requested_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_zone_acquisition_request_pending",
        table_name="zone_acquisition_request",
    )
    op.drop_table("zone_acquisition_request")
    op.drop_column("zone_revision", "control_updated_at")
    op.drop_column("zone_revision", "control_actor")
    op.drop_column("zone_revision", "control_reason")
    op.drop_column("zone_revision", "resume_state")
    op.drop_column("zone_revision", "desired_state")
    op.drop_column("zone_access_grant", "last_verification_status")
    op.drop_column("zone_access_grant", "last_verified_at")
