"""Retire local link frontier and name the Zone Ingestion trust boundary."""

from alembic import op
from sqlalchemy import text

from base_screening.handoff_dispatch import cancel_dispatches
from base_screening.migration_history import apply_snapshot

revision = "20261015_0070"
down_revision = "20261015_0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("""
            UPDATE frontier_provenance
            SET origin_kind='ZONE_INGESTION_DOMAIN'
            WHERE origin_kind='AUTHORITATIVE_DELEGATION'
        """)
    )
    active_dispatch_frontiers = tuple(
        connection.execute(
            text("""
                SELECT DISTINCT item.frontier_id
                FROM frontier_item AS item
                JOIN frontier_provenance AS provenance
                  ON provenance.frontier_id=item.frontier_id
                 AND provenance.active
                 AND provenance.origin_kind='OBSERVED_LINK'
                JOIN cascade_dispatch AS dispatch
                  ON dispatch.frontier_id=item.frontier_id
                 AND dispatch.state NOT IN ('CANCEL_PENDING','CANCELLED')
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM frontier_provenance AS zone_input
                    WHERE zone_input.frontier_id=item.frontier_id
                      AND zone_input.active
                      AND zone_input.origin_kind='ZONE_INGESTION_DOMAIN'
                )
            """)
        ).scalars()
    )
    for frontier_id in active_dispatch_frontiers:
        cancel_dispatches(
            connection,
            frontier_id=str(frontier_id),
            causation_id="adr-0136-authoritative-frontier-only",
        )

    connection.execute(
        text("""
            UPDATE frontier_provenance
            SET active=false
            WHERE origin_kind='OBSERVED_LINK' AND active
        """)
    )
    connection.execute(
        text("""
            UPDATE frontier_item AS item
            SET state='DELEGATION_REMOVED',
                worker_id=NULL,
                lease_expires_at=NULL,
                next_attempt_at=NULL,
                skip_recheck_stage=NULL,
                last_reason_code='UNAUTHORIZED_ADDRESS_SOURCE_RETIRED',
                updated_at=now()
            WHERE NOT EXISTS (
                SELECT 1
                FROM frontier_provenance AS provenance
                WHERE provenance.frontier_id=item.frontier_id
                  AND provenance.active
                  AND provenance.origin_kind='ZONE_INGESTION_DOMAIN'
            )
        """)
    )
    connection.execute(
        text("""
            DO $$
            BEGIN
                IF to_regclass('observed_host') IS NOT NULL THEN
                    EXECUTE 'DROP TRIGGER IF EXISTS '
                        'trg_aelev_observed_host_linked_domain ON observed_host';
                    EXECUTE 'DROP TRIGGER IF EXISTS '
                        'aelev_count_observed_host ON observed_host';
                END IF;
                IF to_regclass('observed_link') IS NOT NULL THEN
                    EXECUTE 'DROP TRIGGER IF EXISTS '
                        'trg_aelev_observed_link_linked_domain ON observed_link';
                    EXECUTE 'DROP TRIGGER IF EXISTS '
                        'aelev_count_observed_link ON observed_link';
                END IF;
            END $$
        """)
    )
    connection.execute(text("DROP FUNCTION IF EXISTS aelev_record_linked_domain()"))
    apply_snapshot(connection, "0070.sql")


def downgrade() -> None:
    raise RuntimeError("Base Screening link-frontier retirement cannot be reversed")
