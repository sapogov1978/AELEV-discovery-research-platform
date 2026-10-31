"""Remove the service-owned placeholder policy from PMS projections."""

import json

from alembic import op
from sqlalchemy import text

from base_screening.policy import policy_digest
from base_screening.policy_projection import execution_definition

revision = "20261015_0064"
down_revision = "20261014_0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    rows = list(
        connection.execute(
            text("""
                SELECT policy.policy_id, policy.version, snapshot.definition
                FROM exploration_policy AS policy
                JOIN policy_snapshot_projection AS snapshot
                  ON snapshot.policy_ref = policy.pms_policy_ref
                WHERE policy.pms_policy_ref IS NOT NULL
            """)
        ).mappings()
    )
    for row in rows:
        definition = execution_definition(dict(row["definition"]))
        connection.execute(
            text("""
                UPDATE exploration_policy
                SET definition = CAST(:definition AS jsonb),
                    definition_digest = :digest
                WHERE policy_id = :policy_id AND version = :version
            """),
            {
                "policy_id": row["policy_id"],
                "version": row["version"],
                "definition": json.dumps(definition, ensure_ascii=False),
                "digest": policy_digest(definition),
            },
        )


def downgrade() -> None:
    raise RuntimeError("Base Screening schema downgrade is not supported")
