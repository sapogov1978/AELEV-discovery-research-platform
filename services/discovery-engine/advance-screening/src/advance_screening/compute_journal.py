"""Commit a possible compute dispatch before crossing the opaque HTTP boundary."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from .events import digest, encode

BLOCKER = "ASC_COMPUTE_RECONCILIATION_REQUIRED"


@dataclass(frozen=True)
class Submission:
    engine: Engine
    job_id: str
    generation: int
    attempt: int
    worker_id: str
    release_digest: str

    def parameters(self) -> dict[str, Any]:
        return {
            "job": self.job_id,
            "generation": self.generation,
            "attempt": self.attempt,
            "worker": self.worker_id,
        }

    def before_send(self, body: bytes) -> None:
        decoded = cast(object, json.loads(body))
        if not isinstance(decoded, dict):
            raise ValueError("ASC_COMPUTE_JOURNAL_REQUEST_INVALID")
        envelope = cast(dict[str, Any], decoded)
        if (
            len(body) > 1048576
            or envelope.get("schema_version") != 1
            or envelope.get("owner") != "advance-screening"
            or envelope.get("task") != "SITE_RELEVANCE"
            or envelope.get("release_digest") != self.release_digest
            or not isinstance(envelope.get("request_id"), str)
            or not 1 <= len(envelope["request_id"]) <= 256
        ):
            raise ValueError("ASC_COMPUTE_JOURNAL_REQUEST_INVALID")
        with self.engine.begin() as connection:
            current = connection.execute(
                text("""
                SELECT job_id FROM stage_job WHERE job_id=:job
                AND generation=:generation AND attempt=:attempt AND worker_id=:worker
                AND state='RUNNING' AND lease_until>=now() FOR UPDATE
                """),
                self.parameters(),
            ).scalar_one_or_none()
            if current is None:
                raise ValueError("ASC_COMPUTE_WORK_LEASE_LOST")
            pending = connection.execute(
                text("""
                SELECT EXISTS(SELECT 1 FROM stage_compute_submission
                WHERE job_id=:job AND state IN ('SENDING','RECEIVED','UNKNOWN'))
                """),
                self.parameters(),
            ).scalar_one()
            if pending:
                raise ValueError(BLOCKER)
            inserted = connection.execute(
                text("""
                INSERT INTO stage_compute_submission(job_id,generation,attempt,
                    worker_id,request_id,release_digest,request_body,request_digest,state)
                VALUES (:job,:generation,:attempt,:worker,:request_id,:release,
                    :body,:digest,'SENDING') ON CONFLICT DO NOTHING RETURNING job_id
                """),
                {
                    **self.parameters(),
                    "request_id": envelope["request_id"],
                    "release": self.release_digest,
                    "body": body,
                    "digest": digest(body),
                },
            ).scalar_one_or_none()
            if inserted is None:
                raise ValueError(BLOCKER)

    def received(self, response: dict[str, Any]) -> None:
        # The HTTP decoder has run; these are canonical task-envelope bytes,
        # explicitly not a claim about the original HTTP JSON serialization.
        body = encode(response)
        if len(body) > 1048576:
            raise ValueError("ASC_COMPUTE_JOURNAL_RESPONSE_TOO_LARGE")
        with self.engine.begin() as connection:
            updated = connection.execute(
                text("""
                UPDATE stage_compute_submission SET state='RECEIVED',
                    response_body=:body,response_digest=:digest,received_at=now()
                WHERE job_id=:job AND generation=:generation AND attempt=:attempt
                    AND worker_id=:worker AND state IN ('SENDING','UNKNOWN')
                    AND response_body IS NULL RETURNING job_id
                """),
                {**self.parameters(), "body": body, "digest": digest(body)},
            ).scalar_one_or_none()
            if updated is None:
                raise ValueError(BLOCKER)

    def not_sent(self, code: str) -> None:
        """Only a proven pre-HTTP identity rejection permits a fresh attempt."""
        if code not in {
            "ASC_COMPUTE_CREDENTIALS_UNAVAILABLE",
            "ASC_COMPUTE_PEER_IDENTITY_REJECTED",
        }:
            raise ValueError("ASC_COMPUTE_NOT_SENT_PROOF_INVALID")
        with self.engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE stage_compute_submission SET state='NOT_SENT',code=:code
                WHERE job_id=:job AND generation=:generation AND attempt=:attempt
                    AND worker_id=:worker AND state='SENDING'
                """),
                {**self.parameters(), "code": code},
            )


def completed(connection: Connection, job: str, generation: int, attempt: int) -> None:
    row = connection.execute(
        text("""
        SELECT state FROM stage_compute_submission
        WHERE job_id=:job AND generation=:generation AND attempt=:attempt FOR UPDATE
        """),
        {"job": job, "generation": generation, "attempt": attempt},
    ).scalar_one_or_none()
    if row is None:
        return  # Explicit non-provider predictors used by isolated owner tests.
    if row != "RECEIVED":
        raise ValueError(BLOCKER)
    connection.execute(
        text("""
        UPDATE stage_compute_submission SET state='COMPLETED',completed_at=now()
        WHERE job_id=:job AND generation=:generation AND attempt=:attempt
        """),
        {"job": job, "generation": generation, "attempt": attempt},
    )


def hold_expired(engine: Engine) -> None:
    # A separate transaction avoids taking domain advisory locks after row locks
    # when Queue.claim subsequently walks ordinary candidates.
    with engine.begin() as connection:
        rows = (
            connection.execute(
                text("""
            UPDATE stage_job j SET state='OPERATOR_REVIEW',review_pending=false,
                worker_id=NULL,lease_until=NULL,error_code=:code
            WHERE j.state='RUNNING' AND j.lease_until<now() AND EXISTS(
                SELECT 1 FROM stage_compute_submission s WHERE s.job_id=j.job_id
                AND s.state IN ('SENDING','RECEIVED','UNKNOWN'))
            RETURNING j.job_id
            """),
                {"code": BLOCKER},
            )
            .scalars()
            .all()
        )
        for job in rows:
            connection.execute(
                text("""
                UPDATE stage_compute_submission SET state='UNKNOWN',code=:code
                WHERE job_id=:job AND state IN ('SENDING','RECEIVED')
                """),
                {"job": job, "code": BLOCKER},
            )
