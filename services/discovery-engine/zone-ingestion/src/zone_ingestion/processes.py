"""Repair only failed/unfinished zone jobs, preserving grants and revisions."""

from sqlalchemy import Connection, text

ROLES = (
    "iana-catalogue",
    "czds-access",
    "zone-acquisition",
    "zone-publication",
    "retention",
)


def reset_unfinished(connection: Connection, role: str) -> bool:
    if role == "zone-acquisition":
        count = connection.execute(text("""
            WITH repair AS (
                SELECT request_id FROM zone_acquisition_request
                WHERE attempt_count > 0 AND (
                    state IN ('REQUESTED','FAILED') OR
                    (state='CLAIMED' AND lease_until <= now())
                )
                LIMIT 1000 FOR UPDATE SKIP LOCKED
            )
            UPDATE zone_acquisition_request SET state='REQUESTED',attempt_count=0,
                available_at=now(),lease_owner=NULL,lease_until=NULL,
                claimed_at=NULL,lease_generation=lease_generation+1
            WHERE request_id IN (SELECT request_id FROM repair)
        """)).rowcount
        remaining = connection.execute(text("""
            SELECT EXISTS(SELECT 1 FROM zone_acquisition_request
                WHERE attempt_count > 0 AND (
                    state IN ('REQUESTED','FAILED') OR
                    (state='CLAIMED' AND lease_until <= now())
                ))
        """)).scalar_one()
        return count < 1000 and not remaining
    if role in {"iana-catalogue", "czds-access"}:
        operation = (
            "IANA_CATALOGUE_SYNC" if role == "iana-catalogue" else "CZDS_ACCESS_SYNC"
        )
        connection.execute(
            text("""
            UPDATE zone_sync_run SET next_scheduled_at=now()
            WHERE run_id = (
                SELECT run_id FROM zone_sync_run WHERE operation=:operation
                ORDER BY started_at DESC LIMIT 1
            ) AND state='FAILED'
        """),
            {"operation": operation},
        )
    # Reset never forces an already successful daily synchronization.
    return True
