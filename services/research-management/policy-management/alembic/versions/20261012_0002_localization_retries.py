"""Preserve localization attempts and allow explicit retry.

Revision ID: 20261012_0002
Revises: 20261012_0001
Create Date: 2026-10-12
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261012_0002"
down_revision = "20261012_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "policy_localization",
        sa.Column("current_attempt", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "policy_localization", sa.Column("requested_translator_ref", sa.String(512))
    )
    op.add_column(
        "policy_translation_line",
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "policy_translation_line", sa.Column("translator_ref", sa.String(512))
    )
    op.drop_constraint(
        "uq_policy_translation_line", "policy_translation_line", type_="unique"
    )
    op.create_unique_constraint(
        "uq_policy_translation_line_attempt",
        "policy_translation_line",
        ["policy_ref", "target_language", "line_index", "attempt"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_policy_translation_line_attempt", "policy_translation_line", type_="unique"
    )
    op.create_unique_constraint(
        "uq_policy_translation_line",
        "policy_translation_line",
        ["policy_ref", "target_language", "line_index"],
    )
    op.drop_column("policy_translation_line", "translator_ref")
    op.drop_column("policy_translation_line", "attempt")
    op.drop_column("policy_localization", "requested_translator_ref")
    op.drop_column("policy_localization", "current_attempt")
