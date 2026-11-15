"""Commit a possible compute dispatch before crossing the opaque HTTP boundary."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Connection, Engine, text

from .contracts import digest, encode

BLOCKER = "DSS_COMPUTE_RECONCILIATION_REQUIRED"


@dataclass(frozen=True)
class Submission:
    engine: Engine
    job_id: str
    attempt: int
    worker_id: str
    release_digest: str

    def parameters(self) -> dict[str, object]:
        return {
            "job": self.job_id,
            "attempt": self.attempt,
            "worker": self.worker_id,
        }

    def before_send(self, body: bytes) -> None:
        decoded = cast(object, json.loads(body))
        if not isinstance(decoded, dict):
            raise ValueError("DSS_COMPUTE_JOURNAL_REQUEST_INVALID")
        envelope = cast(dict[str, object], decoded)
        if (
            len(body) > 1048576
            or envelope.get("schema_version") != 1
            or envelope.get("owner") != "deep-screening"
            or envelope.get("task") != "SENSOR_SURFACE"
            or envelope.get("release_digest") != self.release_digest
            or not isinstance(envelope.get("request_id"), str)
            or not 1 <= len(cast(str, envelope["request_id"])) <= 256
        ):
            raise ValueError("DSS_COMPUTE_JOURNAL_REQUEST_INVALID")
        with self.engine.begin() as connection:
            current = connection.execute(
                text("""
                SELECT j.job_id FROM deep_job j
                JOIN deep_acceptance a USING(acceptance_id)
                WHERE j.job_id=:job AND j.attempt=:attempt AND j.worker_id=:worker
                AND j.state='RUNNING' AND j.lease_until>=now()
                AND a.active FOR UPDATE OF j
                """),
                self.parameters(),
            ).scalar_one_or_none()
            if current is None:
                raise ValueError("DSS_COMPUTE_WORK_LEASE_LOST")
            pending = connection.execute(
                text("""
                SELECT EXISTS(SELECT 1 FROM deep_compute_submission
                WHERE job_id=:job AND state IN ('SENDING','RECEIVED','UNKNOWN'))
                """),
                self.parameters(),
            ).scalar_one()
            if pending:
                raise ValueError(BLOCKER)
            inserted = connection.execute(
                text("""
                INSERT INTO deep_compute_submission(job_id,attempt,
                    worker_id,request_id,release_digest,request_body,request_digest,state)
                VALUES (:job,:attempt,:worker,:request_id,:release,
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

    def received(self, response: dict[str, object]) -> None:
        # The HTTP decoder has run; these are canonical task-envelope bytes,
        # explicitly not a claim about the original HTTP JSON serialization.
        body = encode(response)
        if len(body) > 1048576:
            raise ValueError("DSS_COMPUTE_JOURNAL_RESPONSE_TOO_LARGE")
        with self.engine.begin() as connection:
            updated = connection.execute(
                text("""
                UPDATE deep_compute_submission SET state='RECEIVED',
                    response_body=:body,response_digest=:digest,received_at=now()
                WHERE job_id=:job AND attempt=:attempt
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
            "DSS_MODEL_CREDENTIALS_UNAVAILABLE",
            "DSS_MODEL_PEER_IDENTITY_REJECTED",
        }:
            raise ValueError("DSS_COMPUTE_NOT_SENT_PROOF_INVALID")
        with self.engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE deep_compute_submission SET state='NOT_SENT',code=:code
                WHERE job_id=:job AND attempt=:attempt
                    AND worker_id=:worker AND state='SENDING'
                """),
                {**self.parameters(), "code": code},
            )


def completed(connection: Connection, job: str, attempt: int) -> None:
    row = connection.execute(
        text("""
        SELECT state FROM deep_compute_submission
        WHERE job_id=:job AND attempt=:attempt FOR UPDATE
        """),
        {"job": job, "attempt": attempt},
    ).scalar_one_or_none()
    if row is None:
        return  # Explicit non-provider predictors used by isolated owner tests.
    if row != "RECEIVED":
        raise ValueError(BLOCKER)
    connection.execute(
        text("""
        UPDATE deep_compute_submission SET state='COMPLETED',completed_at=now()
        WHERE job_id=:job AND attempt=:attempt
        """),
        {"job": job, "attempt": attempt},
    )


def hold_expired(engine: Engine) -> None:
    # Expired dispatches become visible review work before any new lease.
    with engine.begin() as connection:
        rows = (
            connection.execute(
                text("""
            UPDATE deep_job j SET state='REVIEW',revision=revision+1,
                worker_id=NULL,lease_until=NULL,error_code=:code
            WHERE j.state='RUNNING' AND j.lease_until<now() AND EXISTS(
                SELECT 1 FROM deep_compute_submission s WHERE s.job_id=j.job_id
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
                UPDATE deep_compute_submission SET state='UNKNOWN',code=:code
                WHERE job_id=:job AND state IN ('SENDING','RECEIVED')
                """),
                {"job": job, "code": BLOCKER},
            )
