"""Owner-local operator read model and durable process-control policy."""

from datetime import datetime
from typing import Any

from aelev_runtime.process_control import ProcessControlConflict, ProcessController
from aelev_runtime.search import search_pattern
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

OWNER = "advance-screening"
HEAD = "20261111_0015"
ROLES = ("consumer", "worker", "outbox", "durable-delivery")
TRAINING_HOLD_SQL = (
    "SELECT EXISTS(SELECT 1 FROM stage_training_job "
    "WHERE state IN ('PENDING','RUNNING')) OR EXISTS(SELECT 1 "
    "FROM stage_training_cycle "
    "WHERE phase NOT IN ('DONE','ROLLED_BACK'))"
)


class PreviewController(ProcessController):
    """Keep the normal command contract, but fail closed on activation/reset."""

    def command(self, role: str, **kwargs: Any) -> dict[str, object]:
        if kwargs.get("action") != "PAUSE":
            raise ProcessControlConflict("ASC_PREVIEW_ACTIVATION_DISABLED")
        return super().command(role, **kwargs)


class RuntimeController(ProcessController):
    """Pause/resume retains history; destructive reset is not a queue action."""

    def command(self, role: str, **kwargs: Any) -> dict[str, object]:
        if kwargs.get("action") == "RESET":
            raise ProcessControlConflict("ASC_RESET_NOT_SUPPORTED")
        try:
            return super().command(role, **kwargs)
        except DBAPIError as error:
            if (
                getattr(getattr(error.orig, "diag", None), "message_primary", "")
                == "ASC_SINGLE_STEP_ACTIVE"
            ):
                raise ProcessControlConflict("ASC_SINGLE_STEP_ACTIVE") from None
            raise


class Repository:
    owner = OWNER

    def __init__(self, database_url: str, *, mode: str = "PREVIEW") -> None:
        if mode not in {"PREVIEW", "SERVICE"}:
            raise ValueError("ASC_MODE_INVALID")
        self.mode = mode
        self.engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            hide_parameters=True,
        )
        self.processes = (
            PreviewController if mode == "PREVIEW" else RuntimeController
        )(
            self.engine,
            roles=ROLES,
            reset=lambda _connection, _role: False,
        )

    def verify_schema(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout='2s'"))
            identity = connection.execute(
                text("SELECT owner, schema_version FROM stage_identity")
            ).one()
            head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            if identity != (OWNER, 13) or head != HEAD:
                raise RuntimeError("ASC_SCHEMA_NOT_READY")
            states = connection.execute(
                text("SELECT role, desired_state FROM process_control")
            ).all()
            if {row.role for row in states} != set(ROLES) or any(
                row.desired_state not in {"PAUSED", "RUNNING"} for row in states
            ):
                raise RuntimeError("ASC_PROCESS_STATE_INVALID")
            if self.mode == "PREVIEW" and any(
                row.desired_state != "PAUSED" for row in states
            ):
                raise RuntimeError("ASC_PREVIEW_PROCESSES_NOT_PAUSED")

    def processing(self) -> dict[str, object]:
        with self.engine.connect() as connection:
            state = connection.execute(
                text("SELECT desired_state FROM process_control WHERE role='worker'")
            ).scalar_one()
            statuses = [
                dict(row)
                for row in connection.execute(
                    text("""
                            SELECT role,worker_id,heartbeat_at,blocker,model_ref FROM
                            stage_runtime_status WHERE heartbeat_at>now()-interval
                            '30 seconds' ORDER BY role,worker_id
                        """)
                ).mappings()
            ]
            training_hold = connection.execute(text(TRAINING_HOLD_SQL)).scalar_one()
        workers = [row for row in statuses if row["role"] == "worker"]
        blocker = (
            "ASC_TRAINING_QUEUE_HELD"
            if training_hold
            else (
                "ASC_PREVIEW_ACTIVATION_DISABLED"
                if self.mode == "PREVIEW"
                else (
                    "ASC_WORKER_UNAVAILABLE"
                    if not workers
                    else next(
                        (row["blocker"] for row in workers if row["blocker"]), None
                    )
                )
            )
        )
        return {
            "processing_enabled": self.mode == "SERVICE"
            and state == "RUNNING"
            and bool(workers)
            and blocker is None,
            "processing_requested": state == "RUNNING",
            "activation_blocker": blocker,
            "runtime": statuses,
        }

    def jobs(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
        active_only: bool = False,
        selection: str | None = None,
        observed_at: datetime | None = None,
        search: str = "",
    ) -> dict[str, object]:
        filters = {
            "all": "true",
            "active": "NOT review_pending AND state IN ('PENDING','RETRY','RUNNING')",
            "pending": "NOT review_pending AND state IN ('PENDING','RETRY')",
            "running": "state='RUNNING'",
            "failed": "state='FAILED'",
            "cancelled": "state='CANCELLED'",
            "cancelled_processed": (
                "state='CANCELLED' AND result IS NOT NULL AND NOT review_pending"
            ),
            "cancelled_unprocessed": (
                "state='CANCELLED' AND (result IS NULL OR review_pending)"
            ),
            "completed": "state='COMPLETED'",
            "accepted": "state='COMPLETED' AND outcome='ACCEPT'",
            "rejected": "state='COMPLETED' AND outcome='REJECT'",
            "uncertain": "state='COMPLETED' AND outcome='REVIEW'",
            "operator": "review_pending AND state NOT IN ('COMPLETED','CANCELLED')",
            "historical_research": "state='COMPLETED' AND outcome='COMPLETED'",
            "missing_outcome": "state='COMPLETED' AND outcome IS NULL",
            "unsupported_outcome": (
                "state='COMPLETED' AND outcome NOT IN "
                "('ACCEPT','REJECT','REVIEW','COMPLETED')"
            ),
            "other": (
                "state='COMPLETED' AND (outcome IS NULL OR outcome NOT IN "
                "('ACCEPT','REJECT','REVIEW'))"
            ),
            "processed": (
                "result IS NOT NULL AND NOT review_pending AND "
                "finished_at<=coalesce(:observed_at,now())"
            ),
            "processed_hour": (
                "result IS NOT NULL AND NOT review_pending AND finished_at BETWEEN "
                "coalesce(:observed_at,now())-interval '1 hour' "
                "AND coalesce(:observed_at,now())"
            ),
            "processed_day": (
                "result IS NOT NULL AND NOT review_pending AND finished_at BETWEEN "
                "coalesce(:observed_at,now())-interval '24 hours' "
                "AND coalesce(:observed_at,now())"
            ),
        }
        if selection is not None and selection not in filters:
            raise ValueError("unsupported job selection")
        condition = (
            filters[selection]
            if selection
            else (
                "NOT review_pending AND state IN ('PENDING','RETRY','RUNNING','FAILED')"
                if active_only
                else "true"
            )
        )
        pattern = search_pattern(search)
        search_ctes = ""
        page_source = "stage_job"
        page_condition = condition
        result_source = "page"
        search_total_column = "NULL::bigint"
        page_window = "OFFSET :offset LIMIT :limit"
        if pattern is not None:
            # Decode the large context once, and reuse one match set for both
            # the page and its total. Global statistics never need its text.
            search_ctes = f"""
                candidates AS MATERIALIZED (
                    SELECT job_id,created_at,finished_at,
                           context->>'url' AS candidate_url
                    FROM stage_job WHERE {condition}
                ),
                matches AS MATERIALIZED (
                    SELECT job_id,created_at,finished_at FROM candidates
                    WHERE lower(coalesce(candidate_url,''))
                        LIKE :search ESCAPE '!'
                    OR lower(regexp_replace(substring(candidate_url FROM
                        '(?i)^https?://([^/?#@]+)(?:[/?#]|$)'), ':[0-9]+$', ''))
                        LIKE :search ESCAPE '!'
                ),
            """
            page_source = "stage_job JOIN filtered_page USING(job_id)"
            page_condition = "true"
            page_window = ""
            result_source = (
                "(SELECT count(*) AS filtered_total FROM matches) AS totals "
                "LEFT JOIN page ON true"
            )
            search_total_column = "totals.filtered_total"
        order = (
            "created_at,job_id"
            if selection in {None, "pending", "active", "running"}
            else "coalesce(finished_at,created_at) DESC,job_id DESC"
        )
        if pattern is not None:
            # Sort only small matching identifiers. Fetch complete card rows
            # by primary key after pagination, not once per matching site.
            search_ctes += f"""
                filtered_page AS MATERIALIZED (
                    SELECT job_id FROM matches ORDER BY {order}
                    OFFSET :offset LIMIT :limit
                ),
            """
        parameters = {
            "offset": offset,
            "limit": limit,
            "observed_at": observed_at,
            "search": pattern,
        }
        with self.engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            rows = (
                connection.execute(
                    # A top-N sort over JSON expressions detoasts every job's
                    # large original context. Materialize the bounded page
                    # first so evidence is decoded only for visible cards.
                    text(f"""
                    WITH {search_ctes} page AS MATERIALIZED (
                        SELECT job_id,frontier_id,context,stage,state,attempt,
                               failure_count,outcome,error_code,created_at,finished_at,review_pending
                        FROM {page_source}
                        WHERE {page_condition}
                        ORDER BY {order} {page_window}
                    )
                    SELECT job_id,frontier_id,context->>'url' AS url,
                           context->>'decision_id' AS decision_id,stage,state,attempt,
                           failure_count,outcome,error_code,created_at,finished_at,review_pending,
                           {search_total_column} AS filtered_total
                    FROM {result_source} ORDER BY {order}
                    """),
                    parameters,
                )
                .mappings()
                .all()
            )
            search_total = rows[0]["filtered_total"] if pattern is not None else None
            statistics = (
                connection.execute(
                    # Reuse the state-count scan, without reading large evidence.
                    # Counts, completion windows and oldest job share one snapshot.
                    text(f"""
                WITH states AS (
                    SELECT state, count(*) AS count,
                        count(*) FILTER (WHERE NOT review_pending AND state IN
                            ('PENDING','RETRY','RUNNING')) AS queue_depth,
                        count(*) FILTER (WHERE review_pending AND state NOT IN
                            ('COMPLETED','CANCELLED')) AS operator_required,
                        count(*) FILTER (WHERE {condition}) AS filtered_total,
                        count(*) FILTER (WHERE state='CANCELLED' AND
                            result IS NOT NULL AND NOT review_pending)
                            AS cancelled_processed,
                        count(*) FILTER (WHERE state='CANCELLED' AND
                            (result IS NULL OR review_pending))
                            AS cancelled_unprocessed,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            finished_at >= now()-interval '1 hour' AND
                            finished_at <= now()) AS completed_last_hour,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            finished_at >= now()-interval '24 hours' AND
                            finished_at <= now()) AS completed_last_24_hours,
                        count(*) FILTER (WHERE result IS NOT NULL
                            AND NOT review_pending AND
                            finished_at <= now()) AS processed_jobs,
                        count(*) FILTER (WHERE result IS NOT NULL
                            AND NOT review_pending AND
                            finished_at >= now()-interval '1 hour' AND
                            finished_at <= now()) AS processed_last_hour,
                        count(*) FILTER (WHERE result IS NOT NULL
                            AND NOT review_pending AND
                            finished_at >= now()-interval '24 hours' AND
                            finished_at <= now()) AS processed_last_24_hours,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome='ACCEPT') AS accepted,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome='REJECT') AS rejected,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome='REVIEW') AS uncertain,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            (outcome IS NULL OR outcome NOT IN
                                ('ACCEPT','REJECT','REVIEW'))) AS other,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome='COMPLETED') AS historical_research,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome IS NULL) AS missing_outcome,
                        count(*) FILTER (WHERE state='COMPLETED' AND
                            outcome NOT IN ('ACCEPT','REJECT','REVIEW','COMPLETED'))
                            AS unsupported_outcome,
                        min(created_at) FILTER (WHERE state IN
                            ('PENDING','RETRY','RUNNING')) AS oldest_pending_at
                    FROM stage_job GROUP BY state
                )
                SELECT coalesce(jsonb_agg(jsonb_build_object(
                        'state',state,'count',count) ORDER BY state),'[]'::jsonb)
                        AS counts,
                    coalesce(sum(filtered_total),0)::bigint AS filtered_total,
                    coalesce(sum(queue_depth),0)::bigint AS queue_depth,
                    coalesce(sum(operator_required),0)::bigint AS operator_required,
                    coalesce(sum(cancelled_processed),0)::bigint AS cancelled_processed,
                    coalesce(sum(cancelled_unprocessed),0)::bigint
                        AS cancelled_unprocessed,
                    coalesce(sum(completed_last_hour),0)::bigint
                        AS completed_last_hour,
                    coalesce(sum(completed_last_24_hours),0)::bigint
                        AS completed_last_24_hours,
                    coalesce(sum(processed_jobs),0)::bigint AS processed_jobs,
                    coalesce(sum(processed_last_hour),0)::bigint
                        AS processed_last_hour,
                    coalesce(sum(processed_last_24_hours),0)::bigint
                        AS processed_last_24_hours,
                    jsonb_build_object(
                        'accepted',coalesce(sum(accepted),0)::bigint,
                        'rejected',coalesce(sum(rejected),0)::bigint,
                        'uncertain',coalesce(sum(uncertain),0)::bigint,
                        'other',coalesce(sum(other),0)::bigint) AS outcomes,
                    jsonb_build_object(
                        'historical_research',coalesce(sum(historical_research),0)::bigint,
                        'missing_outcome',coalesce(sum(missing_outcome),0)::bigint,
                        'unsupported_outcome',coalesce(sum(unsupported_outcome),0)::bigint)
                        AS outcome_details,
                    min(oldest_pending_at) AS oldest_pending_at,
                    now() AS observed_at
                FROM states
                """),
                    parameters,
                )
                .mappings()
                .one()
            )
            published_jobs = connection.execute(
                text("""
                    SELECT count(DISTINCT o.job_id) FROM stage_outbox o
                    JOIN stage_job j ON j.job_id=o.job_id
                    WHERE o.published_at IS NOT NULL AND o.published_at<=now()
                      AND (
                        (o.topic='discovery.advance-screening.site-accepted.v1' AND
                         convert_from(o.payload,'UTF8')::jsonb->>'type'=
                            'com.aelev.advance-screening-site-accepted.v1')
                        OR
                        (o.topic='discovery.connector-build-requests.v4' AND
                         convert_from(o.payload,'UTF8')::jsonb->>'type'=
                            'com.aelev.connector-build-requested.v4')
                        OR
                        (o.topic='discovery.stage-commands.v1' AND
                         convert_from(o.payload,'UTF8')::jsonb->>'type'=
                            'com.aelev.discovery-stage-command.v1' AND
                         convert_from(o.payload,'UTF8')::jsonb->'data'->>'stage'=
                            'RESEARCH' AND
                         convert_from(o.payload,'UTF8')::jsonb->'data'->>'action'=
                            'REQUEST')
                      )
                """)
            ).scalar_one()
            return {
                "owner": self.owner,
                "items": [
                    {
                        key: value
                        for key, value in row.items()
                        if key != "filtered_total"
                    }
                    for row in rows
                    if row["job_id"] is not None
                ],
                "filtered_total": (
                    search_total
                    if search_total is not None
                    else statistics["filtered_total"]
                ),
                "selection": selection,
                "cancellation_details": {
                    "after_processing": statistics["cancelled_processed"],
                    "before_processing": statistics["cancelled_unprocessed"],
                },
                "counts": statistics["counts"],
                "intake": {
                    "received_jobs": sum(row["count"] for row in statistics["counts"])
                    - statistics["cancelled_unprocessed"],
                    "withdrawn_unfinished_jobs": statistics["cancelled_unprocessed"],
                },
                "outcomes": statistics["outcomes"],
                "handoffs": {"published_jobs": published_jobs},
                "queue": {
                    "depth": statistics["queue_depth"],
                    "operator_required": statistics["operator_required"],
                },
                "outcome_details": statistics["outcome_details"],
                "oldest_pending_at": statistics["oldest_pending_at"],
                "progress": {
                    "completed_last_hour": statistics["completed_last_hour"],
                    "completed_last_24_hours": statistics["completed_last_24_hours"],
                    "window_seconds": 86400,
                    "observed_at": statistics["observed_at"],
                },
                # Cancellation preserves result/finished_at. Actual work must
                # not disappear when a later command withdraws its relevance.
                "activity": {
                    "processed_jobs": statistics["processed_jobs"],
                    "completed_last_hour": statistics["processed_last_hour"],
                    "completed_last_24_hours": statistics["processed_last_24_hours"],
                    "window_seconds": 86400,
                    "observed_at": statistics["observed_at"],
                },
            }

    def details(self, job_id: str) -> dict[str, Any]:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("SELECT * FROM stage_job WHERE job_id=:job"), {"job": job_id}
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(job_id)
            result = dict(row)
            result["assessments"] = [
                dict(item)
                for item in connection.execute(
                    text(
                        "SELECT attempt,model_digest,outcome,result,recorded_at "
                        "FROM stage_assessment WHERE job_id=:job ORDER BY attempt"
                    ),
                    {"job": job_id},
                ).mappings()
            ]
            result["operator_decisions"] = [
                dict(item)
                for item in connection.execute(
                    text(
                        "SELECT decision_id,actor,request,response,recorded_at "
                        "FROM stage_operator_decision WHERE job_id=:job "
                        "ORDER BY recorded_at,decision_id"
                    ),
                    {"job": job_id},
                ).mappings()
            ]
            return result

    def close(self) -> None:
        self.processes.close()
        self.engine.dispose()
