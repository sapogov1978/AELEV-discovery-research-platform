"""Add audit-preserving policy replacement and withdrawal states.

Revision ID: 20261013_0003
Revises: 20261012_0002
Create Date: 2026-10-13
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261013_0003"
down_revision = "20261012_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_policy_state", "policy_version", type_="check")
    op.create_check_constraint(
        "ck_policy_state",
        "policy_version",
        "state IN ('DRAFT','ACTIVE','RETIRED','SUPERSEDED','WITHDRAWN')",
    )
    op.add_column("policy_version", sa.Column("lifecycle_actor", sa.String(255)))
    op.add_column(
        "policy_version", sa.Column("lifecycle_at", sa.DateTime(timezone=True))
    )
    op.add_column("policy_version", sa.Column("superseded_by", sa.String(36)))
    op.create_foreign_key(
        "fk_policy_version_superseded_by",
        "policy_version",
        "policy_version",
        ["superseded_by"],
        ["policy_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_policy_version_superseded_by", "policy_version", type_="foreignkey"
    )
    op.drop_column("policy_version", "superseded_by")
    op.drop_column("policy_version", "lifecycle_at")
    op.drop_column("policy_version", "lifecycle_actor")
    op.execute(
        "UPDATE policy_version SET state='DRAFT' "
        "WHERE state IN ('SUPERSEDED','WITHDRAWN')"
    )
    op.drop_constraint("ck_policy_state", "policy_version", type_="check")
    op.create_check_constraint(
        "ck_policy_state",
        "policy_version",
        "state IN ('DRAFT','ACTIVE','RETIRED')",
    )
