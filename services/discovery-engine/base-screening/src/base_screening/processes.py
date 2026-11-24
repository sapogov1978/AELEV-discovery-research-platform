"""Owner-local repair of unfinished work; completed evidence is immutable."""

from sqlalchemy import Connection, text

ROLES = (
    "durable-delivery",
    "snapshot-recovery",
    "triage",
    "outbox",
    "delta-consumer",
)
DEPENDENCIES: dict[str, tuple[str, ...]] = {}

# Only fixed owner-defined identifiers enter this SQL, never API input.
_REPAIRS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "triage": (
        (
            "frontier_item",
            "state IN ('RETRY_SCHEDULED','EXHAUSTED') AND attempt_count > 0 "
            "AND (lease_expires_at IS NULL OR lease_expires_at <= now())",
            "state='RETRY_SCHEDULED',attempt_count=0,next_attempt_at=now(),"
            "worker_id=NULL,lease_expires_at=NULL",
        ),
    ),
    "outbox": (
        ("outbox_event", "state='PENDING' AND attempt_count > 0", "attempt_count=0"),
    ),
}


def reset_unfinished(connection: Connection, role: str) -> bool:
    if (
        role == "triage"
        and connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM frontier_batch WHERE state='RUNNING')")
        ).scalar_one()
    ):
        return False
    if role == "durable-delivery":
        from aelev_delivery.processes import reset_unfinished as reset_delivery

        return reset_delivery(connection)
    done = True
    for table, condition, assignment in _REPAIRS.get(role, ()):
        count = connection.execute(
            text(
                f"WITH repair AS (SELECT ctid FROM {table} WHERE {condition} "
                "LIMIT 1000 FOR UPDATE SKIP LOCKED) "
                f"UPDATE {table} SET {assignment} "
                "WHERE ctid IN (SELECT ctid FROM repair)"
            )
        ).rowcount
        remaining = connection.execute(
            text(f"SELECT EXISTS(SELECT 1 FROM {table} WHERE {condition})")
        ).scalar_one()
        done = done and count < 1000 and not remaining
    # Pending jobs and expired leases already recover in their normal queues.
    # Completed policy applications and offsets are never reset here.
    return done
