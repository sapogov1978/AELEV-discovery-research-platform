"""Rebuildable owner-only Kafka publication statistics, not recipient receipts."""

from typing import Any

from sqlalchemy import Engine, text

from .handoff import ACCEPTED_TOPIC, REVOKED_TOPIC


def publication_status(engine: Engine) -> dict[str, Any]:
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        connection.execute(text("SET LOCAL statement_timeout='5s'"))
        rows = (
            connection.execute(
                text("""
            SELECT o.topic,
              count(*) FILTER (WHERE o.published_at IS NOT NULL) AS published,
              count(*) FILTER (WHERE o.published_at IS NULL AND
                (j.state IS DISTINCT FROM 'CANCELLED' OR o.topic=:revoked)) AS pending,
              count(*) FILTER (WHERE o.published_at IS NULL AND
                j.state='CANCELLED' AND o.topic=:accepted) AS suppressed
            FROM stage_outbox o LEFT JOIN stage_job j ON j.job_id=o.job_id
            WHERE o.topic IN (:accepted,:revoked) GROUP BY o.topic
        """),
                {"accepted": ACCEPTED_TOPIC, "revoked": REVOKED_TOPIC},
            )
            .mappings()
            .all()
        )
        observed_at = connection.execute(text("SELECT now()")).scalar_one().isoformat()
    counts = {row["topic"]: dict(row) for row in rows}
    return {
        "owner": "advance-screening",
        "observed_at": observed_at,
        "topics": [
            counts.get(
                topic, {"topic": topic, "published": 0, "pending": 0, "suppressed": 0}
            )
            for topic in (ACCEPTED_TOPIC, REVOKED_TOPIC)
        ],
    }
