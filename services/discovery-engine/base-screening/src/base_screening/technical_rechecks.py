"""Owner-local recovery and scalar diagnostics of postponed technical reads."""

from datetime import datetime
from typing import cast

from sqlalchemy import Connection, text
from sqlalchemy.engine import RowMapping


def defer_exhausted(
    connection: Connection,
    *,
    recheck_seconds: int,
    domain_name_scope: str | None,
    batch_size: int,
) -> int:
    """Move bounded exhausted reads onto the existing durable schedule."""
    connection.execute(text("SET LOCAL statement_timeout='5s'"))
    row = connection.execute(
        text("""
        WITH candidates AS MATERIALIZED (
            SELECT item.frontier_id FROM frontier_item item
            WHERE item.state='EXHAUSTED'
              AND (item.lease_expires_at IS NULL OR item.lease_expires_at<=now())
              AND (CAST(:scope AS text) IS NULL OR item.domain_name=:scope)
              AND EXISTS (SELECT 1 FROM frontier_provenance p
                  WHERE p.frontier_id=item.frontier_id AND p.active)
            ORDER BY item.frontier_id COLLATE "C"
            LIMIT :batch_size FOR UPDATE OF item SKIP LOCKED
        ), repaired AS (
            UPDATE frontier_item item SET state='RECHECK',attempt_count=0,
                worker_id=NULL,lease_expires_at=NULL,
                next_attempt_at=now()+make_interval(secs=>:seconds),
                triage_reason_codes=ARRAY['TECHNICAL_RECHECK_DEFERRED',
                    COALESCE(last_reason_code,'RETRY_BUDGET_EXHAUSTED')],
                last_reason_code='TECHNICAL_RECHECK_DEFERRED',updated_at=now()
            FROM candidates WHERE item.frontier_id=candidates.frontier_id
            RETURNING item.frontier_id
        ) SELECT count(*) FROM repaired
        """),
        {
            "scope": domain_name_scope,
            "batch_size": batch_size,
            "seconds": recheck_seconds,
        },
    ).scalar_one()
    return int(row)


def technical_recheck_rows(connection: Connection) -> list[RowMapping]:
    """Read the compact transactional projection in bounded keyset pages."""
    result: list[RowMapping] = []
    cursor: str | None = None
    while True:
        condition = "" if cursor is None else 'AND frontier_id COLLATE "C">:cursor'
        rows = (
            connection.execute(
                text(f"""
            SELECT frontier_id COLLATE "C" AS frontier_id,domain_name,next_attempt_at
            FROM crawler_technical_recheck_schedule
            WHERE true {condition}
                ORDER BY frontier_id COLLATE "C" LIMIT 4096
        """),
                {} if cursor is None else {"cursor": cursor},
            )
            .mappings()
            .all()
        )
        result.extend(rows)
        if len(rows) < 4096:
            return result
        cursor = str(rows[-1]["frontier_id"])


def technical_recheck_progress(
    connection: Connection,
    *,
    rows: list[RowMapping] | None = None,
) -> dict[str, object]:
    """Summarize scheduled technical retries without loading the frontier."""
    if rows is None:
        aggregate = (
            connection.execute(
                text("""
            SELECT count(DISTINCT domain_name) AS scheduled_domains,
                   min(next_attempt_at) AS next_attempt_at
            FROM crawler_technical_recheck_schedule
        """)
            )
            .mappings()
            .one()
        )
        return dict(aggregate)
    scheduled = rows
    times = [
        cast(datetime, row["next_attempt_at"])
        for row in scheduled
        if row["next_attempt_at"] is not None
    ]
    return {
        "scheduled_domains": len({row["domain_name"] for row in scheduled}),
        "next_attempt_at": min(times) if times else None,
    }
