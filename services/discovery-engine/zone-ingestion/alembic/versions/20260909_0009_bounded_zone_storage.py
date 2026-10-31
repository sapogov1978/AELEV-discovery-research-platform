"""Bound normalized artifacts and compact delivered payloads.

Revision ID: 20260909_0009
Revises: 20260908_0008
Create Date: 2026-09-09
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20260909_0009"
down_revision = "20260908_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "zone_revision",
        sa.Column("normalized_artifact_digest", sa.String(71)),
    )
    op.add_column(
        "zone_revision",
        sa.Column(
            "normalized_artifact_encoding",
            sa.String(16),
            server_default="IDENTITY",
            nullable=False,
        ),
    )
    op.add_column(
        "zone_revision",
        sa.Column("artifact_deleted_at", sa.DateTime(timezone=True)),
    )
    for column_name in (
        "added_delta_count",
        "removed_delta_count",
        "nameservers_changed_delta_count",
        "reintroduced_delta_count",
    ):
        op.add_column(
            "zone_revision",
            sa.Column(
                column_name,
                sa.BigInteger(),
                server_default="0",
                nullable=False,
            ),
        )
    op.execute("""UPDATE zone_revision
           SET normalized_artifact_digest = normalized_digest
           WHERE normalized_object_key IS NOT NULL""")
    op.execute("""UPDATE zone_revision
           SET added_delta_count = delegation_count
           WHERE previous_revision_id IS NULL
             AND delegation_count IS NOT NULL""")
    op.execute("""WITH counts AS (
               SELECT events.revision_id,
                      count(*) FILTER (
                          WHERE change->>'operation' = 'ADDED'
                      ) AS added,
                      count(*) FILTER (
                          WHERE change->>'operation' = 'REMOVED'
                      ) AS removed,
                      count(*) FILTER (
                          WHERE change->>'operation' = 'NAMESERVERS_CHANGED'
                      ) AS nameservers_changed,
                      count(*) FILTER (
                          WHERE change->>'operation' = 'REINTRODUCED'
                      ) AS reintroduced
               FROM outbox_event AS events
               JOIN zone_revision AS revision
                 ON revision.revision_id = events.revision_id
               CROSS JOIN LATERAL json_array_elements(
                   events.payload->'data'->'changes'
               ) AS change
               WHERE revision.previous_revision_id IS NOT NULL
               GROUP BY events.revision_id
           )
           UPDATE zone_revision AS revision
           SET added_delta_count = counts.added,
               removed_delta_count = counts.removed,
               nameservers_changed_delta_count = counts.nameservers_changed,
               reintroduced_delta_count = counts.reintroduced
           FROM counts
           WHERE revision.revision_id = counts.revision_id""")

    for table_name in ("outbox_event", "outbox_event_quarantine"):
        op.add_column(table_name, sa.Column("payload_size", sa.BigInteger()))
        op.add_column(
            table_name,
            sa.Column("payload_compacted_at", sa.DateTime(timezone=True)),
        )
        op.execute(f"""UPDATE {table_name}
                SET payload_size = pg_column_size(payload)
                WHERE payload IS NOT NULL""")
        op.alter_column(
            table_name,
            "payload",
            existing_type=sa.JSON(),
            nullable=True,
        )


def downgrade() -> None:
    for table_name in ("outbox_event_quarantine", "outbox_event"):
        op.execute(f"""UPDATE {table_name} SET payload = '{{}}'::json
                WHERE payload IS NULL""")
        op.alter_column(
            table_name,
            "payload",
            existing_type=sa.JSON(),
            nullable=False,
        )
        op.drop_column(table_name, "payload_compacted_at")
        op.drop_column(table_name, "payload_size")
    op.drop_column("zone_revision", "artifact_deleted_at")
    op.drop_column("zone_revision", "reintroduced_delta_count")
    op.drop_column("zone_revision", "nameservers_changed_delta_count")
    op.drop_column("zone_revision", "removed_delta_count")
    op.drop_column("zone_revision", "added_delta_count")
    op.drop_column("zone_revision", "normalized_artifact_encoding")
    op.drop_column("zone_revision", "normalized_artifact_digest")
