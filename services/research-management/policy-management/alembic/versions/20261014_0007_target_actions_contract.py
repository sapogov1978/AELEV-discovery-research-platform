"""Record the response contract without rewriting preserved policy versions."""

import sqlalchemy as sa

from alembic import op

revision = "20261014_0007"
down_revision = "20261013_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "localization_request",
        sa.Column(
            "contract_major",
            sa.SmallInteger(),
            nullable=False,
            server_default="3",
        ),
    )
    op.create_check_constraint(
        "ck_pms_localization_contract_major",
        "localization_request",
        "contract_major IN (3,4)",
    )


def downgrade() -> None:
    raise RuntimeError("Policy v4 request identities must be preserved")
