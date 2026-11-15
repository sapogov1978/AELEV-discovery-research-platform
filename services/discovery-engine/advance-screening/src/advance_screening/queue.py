"""Own transactional intake, monotonic cancellation and fenced bounded work."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text

from . import compute_journal
from .events import COMMAND_TOPIC, LIFECYCLE_TOPIC, digest, encode, parse, unwrap


@dataclass(frozen=True)
class Lease:
    job_id: str
    frontier_id: str
    generation: int
    attempt: int
    worker_id: str
    context: dict[str, Any]
    model_digest: str | None = None


class Queue:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def renew(self, lease: Lease, step_id: str | None = None) -> bool:
        """Keep a bounded site read/inference fenced without a long transaction."""
        with self.engine.begin() as connection:
            valid = (
                connection.execute(
                    text("""
                UPDATE stage_job SET lease_until=now()+interval '120 seconds'
                WHERE job_id=:job AND generation=:generation AND attempt=:attempt
                  AND worker_id=:worker AND state='RUNNING' AND lease_until>=now()
                RETURNING job_id
            """),
                    {
                        "job": lease.job_id,
                        "generation": lease.generation,
                        "attempt": lease.attempt,
                        "worker": lease.worker_id,
                    },
                ).scalar_one_or_none()
                is not None
            )
            if valid and step_id is not None:
                renewed = connection.execute(
                    text("""
                    UPDATE stage_single_step
                    SET lease_until=now()+interval '120 seconds'
                    WHERE request_id=:id AND state='RUNNING' AND lease_until>=now()
                    RETURNING request_id
                """),
                    {"id": step_id},
                ).scalar_one_or_none()
                if renewed is None:
                    connection.rollback()
                    return False
            return valid

    def save_snapshot(
        self, lease: Lease, url: str, status: int, headers: dict[str, str], body: bytes
    ) -> str:
        """Retain the exact bounded public response under the current attempt."""
        if len(body) > 131072:
            raise ValueError("ASC_SNAPSHOT_TOO_LARGE")
        safe_headers = {
            key: value
            for key, value in headers.items()
            if key
            in {
                "content-type",
                "content-encoding",
                "location",
                "x-aelev-response-truncated",
            }
        }
        identifier = digest(
            encode(
                {
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "url": url,
                    "status": status,
                    "headers": safe_headers,
                    "body_digest": digest(body),
                }
            )
        )
        with self.engine.begin() as connection:
            current = connection.execute(
                text("""
                SELECT job_id FROM stage_job WHERE job_id=:job AND attempt=:attempt
                  AND generation=:generation AND worker_id=:worker
                  AND state='RUNNING' AND lease_until>=now() FOR UPDATE
            """),
                {
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "generation": lease.generation,
                    "worker": lease.worker_id,
                },
            ).scalar_one_or_none()
            if current is None:
                raise ValueError("ASC_SNAPSHOT_LEASE_LOST")
            connection.execute(
                text("""
                INSERT INTO stage_site_snapshot(
                    snapshot_id,job_id,attempt,url,status,headers,body,body_digest)
                VALUES(:id,:job,:attempt,:url,:status,
                       CAST(:headers AS jsonb),:body,:digest)
                ON CONFLICT(snapshot_id) DO NOTHING
            """),
                {
                    "id": identifier,
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "url": url,
                    "status": status,
                    "headers": encode(safe_headers).decode(),
                    "body": body,
                    "digest": digest(body),
                },
            )
        return identifier

    @staticmethod
    def _cancel_outgoing(connection: Connection, job_id: str) -> None:
        import json

        from .handoff import cancellation

        rows = (
            connection.execute(
                text("""
                        SELECT topic,payload,partition_key FROM stage_outbox WHERE
                        job_id=:job AND topic IN
                        ('discovery.stage-commands.v1','discovery.connector-build-requests.v4',
                         'discovery.advance-screening.site-accepted.v1')
                        AND (topic<>'discovery.stage-commands.v1' OR
                             convert_from(payload,'UTF8')::jsonb->'data'->>'action'='REQUEST')
                        ORDER BY created_at,event_id
                    """),
                {"job": job_id},
            )
            .mappings()
            .all()
        )
        for row in rows:
            topic, raw = cancellation(row["topic"], bytes(row["payload"]))
            connection.execute(
                text("""
                        INSERT INTO
                        stage_outbox(event_id,topic,partition_key,payload,job_id)
                        VALUES (:id,:topic,:key,:raw,:job) ON CONFLICT DO NOTHING
                    """),
                {
                    "id": json.loads(raw)["id"],
                    "topic": topic,
                    "key": row["partition_key"],
                    "raw": raw,
                    "job": job_id,
                },
            )

    @staticmethod
    def lock(connection: Connection, identity: str) -> None:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": identity},
        )

    @classmethod
    def publishable(cls, connection: Connection, event_id: str) -> bool:
        import json

        row = (
            connection.execute(
                text("""
            SELECT o.job_id,o.payload,j.context FROM stage_outbox o
            LEFT JOIN stage_job j ON j.job_id=o.job_id WHERE o.event_id=:id
        """),
                {"id": event_id},
            )
            .mappings()
            .one()
        )
        payload = json.loads(bytes(row["payload"]))
        control = (
            payload["data"].get("action") == "CANCEL"
            or payload["type"] == "com.aelev.connector-build-request-revoked.v1"
            or payload["type"]
            == "com.aelev.advance-screening-site-acceptance-revoked.v1"
        )
        if row["context"] is not None:
            current = cls.guard_status(connection, row["context"]) == "CURRENT"
            cls.lock(connection, "job:" + row["job_id"])
            state = connection.execute(
                text("SELECT state FROM stage_job WHERE job_id=:id"),
                {"id": row["job_id"]},
            ).scalar_one()
            if not control and (not current or state == "CANCELLED"):
                return False
        return connection.execute(
            text("SELECT published_at IS NULL FROM stage_outbox WHERE event_id=:id"),
            {"id": event_id},
        ).scalar_one()

    @staticmethod
    def _inbox(connection: Connection, identifier: str, raw: bytes) -> bool:
        existing = connection.execute(
            text("SELECT digest FROM stage_inbox WHERE event_id=:id"),
            {"id": identifier},
        ).scalar_one_or_none()
        if existing is not None:
            if existing != digest(raw):
                raise ValueError("ASC_EVENT_ID_COLLISION")
            return False
        connection.execute(
            text("""
                    INSERT INTO stage_inbox(event_id,digest,payload) VALUES
                    (:id,:digest,:raw)
                """),
            {"id": identifier, "digest": digest(raw), "raw": raw},
        )
        return True

    @classmethod
    def guard_status(cls, connection: Connection, context: dict[str, Any]) -> str:
        guard = context.get("delegation_guard")
        if guard is None:
            return "CURRENT"  # Immutable historical commands predate ADR-0126.
        cls.lock(connection, "domain:" + guard["domain_name"])
        row = (
            connection.execute(
                text("""
                        SELECT delegation_generation,state,zone_name FROM
                        domain_delegation_lifecycle WHERE domain_name=:domain
                    """),
                {"domain": guard["domain_name"]},
            )
            .mappings()
            .one_or_none()
        )
        generation = guard["delegation_generation"]
        if row is None:
            return "CURRENT" if generation == 1 else "WAITING"
        if row["zone_name"] != guard["zone_name"]:
            return "STALE"
        if row["delegation_generation"] < generation:
            return "WAITING"
        return (
            "CURRENT"
            if row["delegation_generation"] == generation and row["state"] == "ACTIVE"
            else "STALE"
        )

    def accept(self, topic: str, _key: str, raw: bytes) -> None:
        if topic == LIFECYCLE_TOPIC:
            self.lifecycle(raw)
            return
        if topic != COMMAND_TOPIC:
            raise ValueError("ASC_INPUT_TOPIC_NOT_SUPPORTED")
        envelope = parse("DiscoveryStageCommand", raw)
        data = envelope["data"]
        if data["stage"] != "SCREENING":
            return
        if envelope["source"] not in {
            "urn:aelev:base-screening",
            "urn:aelev:web-discovery-crawler",
        }:
            raise ValueError("ASC_COMMAND_PRODUCER_INVALID")
        context = data["context"]
        unwrap(context["features"])
        unwrap(context["policy_definition"])
        with self.engine.begin() as connection:
            # Domain before job everywhere prevents lifecycle/claim deadlocks.
            status = self.guard_status(connection, context)
            self.lock(connection, "job:" + data["job_id"])
            if not self._inbox(connection, envelope["id"], raw):
                return
            existing = (
                connection.execute(
                    text("""
                            SELECT frontier_id,generation,context FROM stage_job
                            WHERE job_id=:id FOR UPDATE
                        """),
                    {"id": data["job_id"]},
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None and (
                existing["frontier_id"] != data["frontier_id"]
                or existing["generation"] != data["generation"]
                or existing["context"] != context
            ):
                raise ValueError("ASC_JOB_ID_COLLISION")
            cancelled = data["action"] == "CANCEL" or status == "STALE"
            if cancelled:
                self._cancel_outgoing(connection, data["job_id"])
            connection.execute(
                text("""
                INSERT INTO
                stage_job(job_id,frontier_id,generation,stage,state,context,finished_at,error_code)
                VALUES (:id,:frontier,:generation,'SCREENING',:state,CAST(:context AS
                jsonb),
                        CASE WHEN :cancelled THEN now() END,:error)
                ON CONFLICT(job_id) DO UPDATE SET
                    state=CASE WHEN :cancelled THEN 'CANCELLED' ELSE stage_job.state
                    END,
                    finished_at=CASE WHEN :cancelled THEN
                    coalesce(stage_job.finished_at,now()) ELSE stage_job.finished_at
                    END,
                    worker_id=CASE WHEN :cancelled THEN NULL ELSE stage_job.worker_id
                    END,
                    lease_until=CASE WHEN :cancelled THEN NULL ELSE
                    stage_job.lease_until END
            """),
                {
                    "id": data["job_id"],
                    "frontier": data["frontier_id"],
                    "generation": data["generation"],
                    "context": encode(context).decode(),
                    "state": "CANCELLED" if cancelled else "PENDING",
                    "cancelled": cancelled,
                    "error": (
                        "STALE_DELEGATION_GENERATION" if status == "STALE" else None
                    ),
                },
            )

    def lifecycle(self, raw: bytes) -> None:
        envelope = parse("DomainDelegationLifecycleChanged", raw)
        if envelope["source"] != "urn:aelev:zone-ingestion":
            raise ValueError("ASC_LIFECYCLE_PRODUCER_INVALID")
        data = envelope["data"]
        with self.engine.begin() as connection:
            self.lock(connection, "domain:" + data["domain_name"])
            self.lock(connection, "event:" + envelope["id"])
            if not self._inbox(connection, envelope["id"], raw):
                return
            current = (
                connection.execute(
                    text("""
                            SELECT * FROM domain_delegation_lifecycle WHERE
                            domain_name=:domain FOR UPDATE
                        """),
                    {"domain": data["domain_name"]},
                )
                .mappings()
                .one_or_none()
            )
            if current is not None:
                if current["zone_name"] != data["zone_name"]:
                    raise ValueError("ASC_LIFECYCLE_ZONE_CONFLICT")
                if current["delegation_generation"] > data["delegation_generation"] or (
                    current["delegation_generation"] == data["delegation_generation"]
                    and current["state"] == "REMOVED"
                ):
                    return
            connection.execute(
                text("""
                INSERT INTO
                domain_delegation_lifecycle(domain_name,zone_name,delegation_generation,state,zone_revision_id,event_id)
                VALUES
                (:domain_name,:zone_name,:delegation_generation,:state,:zone_revision_id,:event_id)
                ON CONFLICT(domain_name) DO UPDATE SET
                delegation_generation=excluded.delegation_generation,
                    state=excluded.state,zone_revision_id=excluded.zone_revision_id,event_id=excluded.event_id,updated_at=now()
            """),
                {**data, "event_id": envelope["id"]},
            )
            cancelled_jobs = (
                connection.execute(
                    text("""
                UPDATE stage_job SET state='CANCELLED',worker_id=NULL,lease_until=NULL,
                    finished_at=coalesce(finished_at,now()),error_code='STALE_DELEGATION_GENERATION'
                WHERE context->'delegation_guard'->>'domain_name'=:domain
                  AND (context->'delegation_guard'->>'delegation_generation')::bigint
                      <= :generation - CASE WHEN :state='ACTIVE' THEN 1 ELSE 0 END
                  AND state IN ('PENDING','RETRY','RUNNING','FAILED','COMPLETED',
                                'OPERATOR_REVIEW')
                RETURNING job_id
            """),
                    {
                        "domain": data["domain_name"],
                        "generation": data["delegation_generation"],
                        "state": data["state"],
                    },
                )
                .scalars()
                .all()
            )
            for job_id in cancelled_jobs:
                self._cancel_outgoing(connection, job_id)

    def claim(
        self,
        worker_id: str,
        model_digest: str | None = None,
        *,
        job_id: str | None = None,
        policy_refs: tuple[str, ...] | None = None,
    ) -> Lease | None:
        # Select candidates without locks; then acquire domain before row lock.
        compute_journal.hold_expired(self.engine)
        with self.engine.begin() as connection:
            Queue.lock(connection, "advance-screening:training-request")
            hold = connection.execute(
                text(
                    "SELECT phase FROM stage_training_cycle "
                    "WHERE phase NOT IN ('DONE','ROLLED_BACK') LIMIT 1"
                )
            ).scalar_one_or_none()
            active_training = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_training_job "
                    "WHERE state IN ('PENDING','RUNNING'))"
                )
            ).scalar_one()
            if hold not in {None, "RECHECK"} or (active_training and hold != "RECHECK"):
                return None
            candidates = (
                connection.execute(
                    text("""
                SELECT j.job_id,j.context FROM stage_job j
                LEFT JOIN domain_delegation_lifecycle d
                  ON d.domain_name=j.context->'delegation_guard'->>'domain_name'
                WHERE j.stage='SCREENING' AND NOT EXISTS(
                    SELECT 1 FROM stage_compute_submission s WHERE s.job_id=j.job_id
                    AND s.state IN ('SENDING','RECEIVED','UNKNOWN')) AND
                ((j.state IN ('PENDING','RETRY') AND j.available_at<=now()) OR
                 (j.state='RUNNING' AND j.lease_until<now()) OR
                 (j.review_pending AND j.state IN ('OPERATOR_REVIEW','FAILED') AND
                  CAST(:model_digest AS text) IS NOT NULL AND
                  NOT EXISTS (SELECT 1 FROM stage_assessment a WHERE
                      a.job_id=j.job_id AND a.model_digest=:model_digest AND
                      a.outcome IN ('ACCEPT','REJECT','REVIEW','FAILED'))))
                AND (NOT CAST(:policy_scoped AS boolean) OR j.context->>'policy_ref'
                     IN (SELECT jsonb_array_elements_text(
                         CAST(:policy_refs AS jsonb))))
                AND (NOT CAST(:recheck_only AS boolean) OR j.review_pending)
                AND (CAST(:job_id AS text) IS NULL OR j.job_id=:job_id)
                AND (NOT (j.context ? 'delegation_guard') OR
                    (d.domain_name IS NULL AND
                     j.context->'delegation_guard'->>'delegation_generation'='1') OR
                    (d.state='ACTIVE' AND d.delegation_generation=
                     (j.context->'delegation_guard'->>'delegation_generation')::bigint))
                ORDER BY j.review_pending DESC,j.created_at,j.job_id LIMIT 100
            """),
                    {
                        "model_digest": model_digest,
                        "job_id": job_id,
                        "policy_refs": encode(list(policy_refs or ())).decode(),
                        "policy_scoped": policy_refs is not None,
                        "recheck_only": hold == "RECHECK",
                    },
                )
                .mappings()
                .all()
            )
            for candidate in candidates:
                if self.guard_status(connection, candidate["context"]) != "CURRENT":
                    continue
                row = (
                    connection.execute(
                        text("""
                    WITH candidate AS (SELECT j.job_id FROM stage_job j
                        WHERE j.job_id=:id AND NOT EXISTS(
                            SELECT 1 FROM stage_compute_submission s
                            WHERE s.job_id=j.job_id AND
                            s.state IN ('SENDING','RECEIVED','UNKNOWN')) AND
                        ((j.state IN ('PENDING','RETRY') AND j.available_at<=now()) OR
                         (j.state='RUNNING' AND j.lease_until<now()) OR
                         (j.review_pending AND j.state IN ('OPERATOR_REVIEW','FAILED')
                          AND CAST(:model_digest AS text) IS NOT NULL AND
                          NOT EXISTS (SELECT 1 FROM stage_assessment a WHERE
                              a.job_id=j.job_id AND a.model_digest=:model_digest AND
                              a.outcome IN ('ACCEPT','REJECT','REVIEW','FAILED'))))
                        AND (NOT CAST(:policy_scoped AS boolean) OR
                             j.context->>'policy_ref' IN
                             (SELECT jsonb_array_elements_text(
                                 CAST(:policy_refs AS jsonb))))
                        AND (NOT CAST(:recheck_only AS boolean) OR j.review_pending)
                        FOR UPDATE SKIP LOCKED)
                    UPDATE stage_job SET
                    state='RUNNING',attempt=attempt+1,worker_id=:worker,
                        failure_count=CASE WHEN state='FAILED' AND review_pending
                            THEN 0 ELSE failure_count END,
                        lease_until=now()+interval '120 seconds',error_code=NULL
                    WHERE job_id IN (SELECT job_id FROM candidate) RETURNING *
                """),
                        {
                            "id": candidate["job_id"],
                            "worker": worker_id,
                            "model_digest": model_digest,
                            "policy_refs": encode(list(policy_refs or ())).decode(),
                            "policy_scoped": policy_refs is not None,
                            "recheck_only": hold == "RECHECK",
                        },
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is not None:
                    return Lease(
                        row["job_id"],
                        row["frontier_id"],
                        row["generation"],
                        row["attempt"],
                        worker_id,
                        row["context"],
                        model_digest,
                    )
        return None

    def complete(
        self,
        lease: Lease,
        outcome: str,
        result: dict[str, Any],
        outgoing: tuple[str, bytes] | None,
    ) -> bool:
        if outcome not in {"ACCEPT", "REJECT", "REVIEW"}:
            raise ValueError("ASC_OUTCOME_INVALID")
        if outcome == "REVIEW" and outgoing is not None:
            raise ValueError("ASC_REVIEW_MUST_STAY_WITH_OWNER")
        with self.engine.begin() as connection:
            if self.guard_status(connection, lease.context) != "CURRENT":
                return False
            self.lock(connection, "job:" + lease.job_id)
            row = connection.execute(
                text("""
                UPDATE stage_job SET state=CASE WHEN :outcome='REVIEW' THEN
                    'OPERATOR_REVIEW' ELSE 'COMPLETED' END,result=CAST(:result AS
                jsonb),outcome=:outcome,
                    review_pending=(:outcome='REVIEW'),
                    finished_at=CASE WHEN :outcome='REVIEW' THEN NULL ELSE now() END,
                    worker_id=NULL,lease_until=NULL,error_code=NULL
                WHERE job_id=:id AND state='RUNNING' AND worker_id=:worker AND
                attempt=:attempt
                    AND generation=:generation AND lease_until>=now() RETURNING job_id
            """),
                {
                    **lease.__dict__,
                    "id": lease.job_id,
                    "worker": lease.worker_id,
                    "result": encode(result).decode(),
                    "outcome": outcome,
                },
            ).scalar_one_or_none()
            if row is None:
                return False
            compute_journal.completed(
                connection, lease.job_id, lease.generation, lease.attempt
            )
            connection.execute(
                text("""
                INSERT INTO stage_assessment(job_id,attempt,model_digest,outcome,result)
                VALUES (:job,:attempt,:model,:outcome,CAST(:result AS jsonb))
            """),
                {
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "model": result.get("bundle_digest"),
                    "outcome": outcome,
                    "result": encode(result).decode(),
                },
            )
            if outgoing is not None:
                topic, raw = outgoing
                import json

                from .handoff import partition_key

                connection.execute(
                    text("""
                            INSERT INTO
                            stage_outbox(event_id,topic,partition_key,payload,job_id)
                            VALUES (:id,:topic,:key,:raw,:job)
                        """),
                    {
                        "id": json.loads(raw)["id"],
                        "topic": topic,
                        "key": partition_key(topic, raw, lease.frontier_id),
                        "raw": raw,
                        "job": lease.job_id,
                    },
                )
            return True

    def fail(
        self,
        lease: Lease,
        code: str,
        *,
        model_attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.engine.begin() as connection:
            # The job row fences both dispatch and its outcome.  Holding this
            # lock first keeps the same ordering as before_send/completion.
            valid = connection.execute(
                text("""SELECT job_id FROM stage_job WHERE job_id=:job AND
                    generation=:generation AND attempt=:attempt AND worker_id=:worker
                    AND state='RUNNING' AND lease_until>=now() FOR UPDATE"""),
                {
                    "job": lease.job_id,
                    "generation": lease.generation,
                    "attempt": lease.attempt,
                    "worker": lease.worker_id,
                },
            ).scalar_one_or_none()
            if valid is None:
                return
            pending = connection.execute(
                text("""SELECT EXISTS(SELECT 1 FROM stage_compute_submission
                    WHERE job_id=:job AND
                    state IN ('SENDING','RECEIVED','UNKNOWN'))"""),
                {"job": lease.job_id},
            ).scalar_one()
            state = connection.execute(
                text("""
                UPDATE stage_job SET state=CASE WHEN :pending THEN 'OPERATOR_REVIEW'
                WHEN failure_count>=2 THEN 'FAILED'
                ELSE 'RETRY' END,
                    review_pending=CASE WHEN :pending THEN false
                        ELSE review_pending END,
                    failure_count=failure_count+CASE WHEN :pending THEN 0 ELSE 1 END,
                    error_code=:code,available_at=now()+interval
                    '30 seconds',
                    worker_id=NULL,lease_until=NULL WHERE job_id=:id AND state='RUNNING'
                    AND worker_id=:worker AND attempt=:attempt AND
                    generation=:generation AND lease_until>=now() RETURNING state
            """),
                {
                    "code": compute_journal.BLOCKER if pending else code,
                    "pending": pending,
                    "id": lease.job_id,
                    "worker": lease.worker_id,
                    "attempt": lease.attempt,
                    "generation": lease.generation,
                },
            ).scalar_one_or_none()
            if state is not None:
                if pending:
                    connection.execute(
                        text("""UPDATE stage_compute_submission
                            SET state='UNKNOWN',code=:code
                            WHERE job_id=:job AND state IN ('SENDING','RECEIVED')"""),
                        {"job": lease.job_id, "code": compute_journal.BLOCKER},
                    )
                connection.execute(
                    text("""
                    INSERT INTO stage_assessment(
                        job_id,attempt,model_digest,outcome,result)
                    VALUES (:job,:attempt,:model,:outcome,CAST(:result AS jsonb))
                """),
                    {
                        "job": lease.job_id,
                        "attempt": lease.attempt,
                        "model": lease.model_digest,
                        "outcome": "COMPUTE_RECONCILIATION"
                        if pending
                        else "FAILED"
                        if state == "FAILED"
                        else "TECHNICAL_ERROR",
                        "result": encode(
                            {
                                "error_code": code,
                                **(
                                    {"runtime_attempts": model_attempts}
                                    if model_attempts is not None
                                    else {}
                                ),
                            }
                        ).decode(),
                    },
                )

    def quarantine(self, coordinate: str, raw: bytes) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text("""
                        INSERT INTO
                        stage_quarantine(coordinate,digest,reason,payload) VALUES
                        (:coordinate,:digest,'ASC_INVALID_INPUT',:raw) ON CONFLICT DO
                        NOTHING
                    """),
                {"coordinate": coordinate, "digest": digest(raw), "raw": raw},
            )
