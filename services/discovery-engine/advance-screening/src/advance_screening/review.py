"""Audited owner-local decisions fence concurrent model reassessment."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import Connection, Engine, text

from .compute_journal import BLOCKER
from .events import digest, encode
from .handoff import outgoing, partition_key
from .model_input import model_request
from .queue import Lease, Queue


class ReviewConflict(ValueError):
    pass


class OperatorReview:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def decide(
        self,
        job_id: str,
        *,
        action: str,
        reason: str,
        comment: str,
        expected_attempt: int,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if action not in {"ACCEPT", "REJECT"} or reason not in (
            {"SUBJECT_MATCH"}
            if action == "ACCEPT"
            else {"SUBJECT_MISMATCH", "TECHNICAL", "LEGAL"}
        ):
            raise ValueError("ASC_OPERATOR_REASON_INVALID")
        request = {
            "job_id": job_id,
            "action": action,
            "reason": reason,
            "comment": comment,
            "expected_attempt": expected_attempt,
            "actor": actor,
        }
        request_digest = digest(encode(request))
        with self.engine.begin() as connection:
            Queue.lock(connection, "operator-command:" + idempotency_key)
            previous = (
                connection.execute(
                    text(
                        "SELECT request_digest,response FROM stage_operator_decision "
                        "WHERE idempotency_key=:key"
                    ),
                    {"key": idempotency_key},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise ReviewConflict("ASC_IDEMPOTENCY_CONFLICT")
                return dict(previous["response"])
            context = connection.execute(
                text("SELECT context FROM stage_job WHERE job_id=:job"), {"job": job_id}
            ).scalar_one_or_none()
            if context is None:
                raise KeyError(job_id)
            if Queue.guard_status(connection, context) != "CURRENT":
                raise ReviewConflict("ASC_DELEGATION_NOT_CURRENT")
            Queue.lock(connection, "job:" + job_id)
            job = (
                connection.execute(
                    text("SELECT * FROM stage_job WHERE job_id=:job FOR UPDATE"),
                    {"job": job_id},
                )
                .mappings()
                .one()
            )
            pending = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_compute_submission "
                    "WHERE job_id=:job "
                    "AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
                ),
                {"job": job_id},
            ).scalar_one()
            if pending:
                raise ReviewConflict(BLOCKER)
            if (
                job["attempt"] != expected_attempt
                or not (
                    job["review_pending"]
                    or self.initial_review_allowed(connection, job)
                )
                or job["state"] in {"COMPLETED", "CANCELLED"}
            ):
                raise ReviewConflict("ASC_OPERATOR_REVIEW_CHANGED")
            decision_id = str(uuid.uuid4())
            decision = {
                "decision_id": decision_id,
                "actor": actor,
                "action": action,
                "reason": reason,
                "comment": comment,
            }
            original = job["result"] or {
                "classification_stage": "OPERATOR",
                "model_ref": None,
                "bundle_digest": None,
                "documents": [{"request": model_request(context), "response": None}],
            }
            result = {**original, "operator_decision": decision}
            if reason == "TECHNICAL":
                result.update(route="SKIP", skip_category="TECHNICAL")
            lease = Lease(
                job_id,
                job["frontier_id"],
                job["generation"],
                job["attempt"],
                "operator",
                context,
            )
            intent = outgoing(lease, action, result, operator_decision_id=decision_id)
            if intent is not None:
                topic, raw = intent
                connection.execute(
                    text("""
                    INSERT INTO stage_outbox(
                        event_id,topic,partition_key,payload,job_id)
                    VALUES (:id,:topic,:key,:raw,:job)
                """),
                    {
                        "id": json.loads(raw)["id"],
                        "topic": topic,
                        "key": partition_key(topic, raw, job["frontier_id"]),
                        "raw": raw,
                        "job": job_id,
                    },
                )
            connection.execute(
                text("""
                UPDATE stage_job SET state='COMPLETED',outcome=:outcome,
                    result=CAST(:result AS jsonb),review_pending=false,
                    finished_at=now(),
                    worker_id=NULL,lease_until=NULL,error_code=NULL WHERE job_id=:job
            """),
                {"job": job_id, "outcome": action, "result": encode(result).decode()},
            )
            response = {
                "job_id": job_id,
                "decision_id": decision_id,
                "outcome": action,
                "state": "COMPLETED",
                "attempt": expected_attempt,
            }
            connection.execute(
                text("""
                INSERT INTO stage_operator_decision(idempotency_key,decision_id,job_id,
                    actor,request_digest,request,response)
                VALUES (:key,:decision,:job,:actor,:digest,
                    CAST(:request AS jsonb),CAST(:response AS jsonb))
            """),
                {
                    "key": idempotency_key,
                    "decision": decision_id,
                    "job": job_id,
                    "actor": actor,
                    "digest": request_digest,
                    "request": encode(request).decode(),
                    "response": encode(response).decode(),
                },
            )
            return response

    @staticmethod
    def initial_review_allowed(connection: Connection, job: Any) -> bool:
        """A human may decide unleased input independently of model readiness."""
        return job["state"] in {"PENDING", "RETRY"} and job["result"] is None
