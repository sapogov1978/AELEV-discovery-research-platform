"""Owner-only, audited resolution of a possibly executed compute request."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from .contracts import digest, encode

PENDING = frozenset({"SENDING", "RECEIVED", "UNKNOWN"})
HASH = re.compile(r"sha256:[0-9a-f]{64}\Z")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}\Z")
READ_JOB = text(
    "SELECT j.*,a.active,a.target_url,a.policy_ref FROM deep_job j "
    "JOIN deep_acceptance a USING(acceptance_id) WHERE j.job_id=:job"
)
LOCK_JOB = text(
    "SELECT j.*,a.active,a.target_url,a.policy_ref FROM deep_job j "
    "JOIN deep_acceptance a USING(acceptance_id) WHERE j.job_id=:job FOR UPDATE OF j"
)
READ_SUBMISSION = text("""SELECT * FROM deep_compute_submission
    WHERE job_id=:job AND submission_id=:submission""")
LOCK_SUBMISSION = text("""SELECT * FROM deep_compute_submission
    WHERE job_id=:job AND submission_id=:submission FOR UPDATE""")


class ReconciliationConflict(ValueError):
    """The exact command/view is no longer current; no mutation was applied."""


def iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def job_version(row: dict[str, Any]) -> str:
    return digest(
        encode(
            {
                "job_id": row["job_id"],
                "revision": row["revision"],
                "failure_count": row["failure_count"],
                "attempt": row["attempt"],
                "state": row["state"],
                "worker_id": row["worker_id"],
                "lease_until": iso(row["lease_until"]),
                "error_code": row["error_code"],
                "acceptance_id": row["acceptance_id"],
                "active": row["active"],
                "target_id": row["target_id"],
                "target_url": row["target_url"],
                "policy_ref": row["policy_ref"],
                "decision": row["decision"],
            }
        )
    )


def submission_version(row: dict[str, Any]) -> str:
    return digest(
        encode(
            {
                "submission_id": str(row["submission_id"]),
                "state": row["state"],
                "request_digest": row["request_digest"],
                "response_digest": row["response_digest"],
                "code": row["code"],
                "received_at": iso(row["received_at"]),
                "completed_at": iso(row["completed_at"]),
            }
        )
    )


def submission_uuid(value: str) -> UUID:
    try:
        identifier = UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("DSS_COMPUTE_RECONCILIATION_ID_INVALID") from None
    if str(identifier) != value:
        raise ValueError("DSS_COMPUTE_RECONCILIATION_ID_INVALID")
    return identifier


def live(row: dict[str, Any], now: datetime) -> bool:
    return bool(
        row["state"] == "RUNNING"
        and row["lease_until"] is not None
        and row["lease_until"] >= now
    )


class Reconciliation:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def queue(
        self, *, offset: int = 0, limit: int = 25, state: str = "PENDING"
    ) -> dict[str, Any]:
        if (
            type(offset) is not int
            or not 0 <= offset <= 1000000
            or type(limit) is not int
            or not 1 <= limit <= 50
            or state not in {"PENDING", "ALL"}
        ):
            raise ValueError("DSS_COMPUTE_RECONCILIATION_PAGE_INVALID")
        with self.engine.begin() as connection:
            connection.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            parameters = {
                "all": state == "ALL",
                "offset": offset,
                "limit": limit,
                "observed": now,
            }
            total = connection.execute(
                text("""
                SELECT count(*) FROM deep_compute_submission s
                JOIN deep_job j ON j.job_id=s.job_id
                WHERE :all OR (s.state IN ('SENDING','RECEIVED','UNKNOWN')
                    AND (j.state<>'RUNNING' OR j.lease_until IS NULL
                         OR j.lease_until<:observed))
            """),
                parameters,
            ).scalar_one()
            rows = (
                connection.execute(
                    text("""
                SELECT s.job_id,s.submission_id,s.request_id,s.attempt,s.state,s.code,
                    s.release_digest,s.request_digest,s.response_digest,
                    s.recorded_at,s.received_at,s.completed_at
                FROM deep_compute_submission s JOIN deep_job j ON j.job_id=s.job_id
                WHERE :all OR (s.state IN ('SENDING','RECEIVED','UNKNOWN')
                    AND (j.state<>'RUNNING' OR j.lease_until IS NULL
                         OR j.lease_until<:observed))
                ORDER BY s.recorded_at DESC,s.submission_id DESC
                OFFSET :offset LIMIT :limit
            """),
                    parameters,
                )
                .mappings()
                .all()
            )
            items: list[dict[str, Any]] = []
            for row in rows:
                job = self._job(connection, row["job_id"])
                items.append(
                    {
                        **self._metadata(dict(row), job, now),
                        "job_id": row["job_id"],
                        "job_version": job_version(job),
                        "job_state": job["state"],
                        "target_url": job["target_url"],
                    }
                )
            return {
                "schema_version": 1,
                "items": items,
                "total": total,
                "offset": offset,
                "limit": limit,
                "state": state,
            }

    @staticmethod
    def _job(
        connection: Connection, job_id: str, *, locked: bool = False
    ) -> dict[str, Any]:
        if not job_id or len(job_id) > 160 or "\x00" in job_id:
            raise ValueError("DSS_COMPUTE_RECONCILIATION_JOB_INVALID")
        row = (
            connection.execute(LOCK_JOB if locked else READ_JOB, {"job": job_id})
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise KeyError(job_id)
        return dict(row)

    @staticmethod
    def _submission(
        connection: Connection, job_id: str, identifier: UUID, *, locked: bool = False
    ) -> dict[str, Any]:
        row = (
            connection.execute(
                LOCK_SUBMISSION if locked else READ_SUBMISSION,
                {"job": job_id, "submission": identifier},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise KeyError(str(identifier))
        return dict(row)

    @staticmethod
    def _metadata(
        row: dict[str, Any], job: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        can_resolve = row["state"] in PENDING and not live(job, now)
        return {
            "submission_id": str(row["submission_id"]),
            "version": submission_version(row),
            "request_id": row["request_id"],
            "attempt": row["attempt"],
            "state": row["state"],
            "code": row["code"],
            "release_digest": row["release_digest"],
            "request_digest": row["request_digest"],
            "response_digest": row["response_digest"],
            "recorded_at": iso(row["recorded_at"]),
            "received_at": iso(row["received_at"]),
            "completed_at": iso(row["completed_at"]),
            "can_reconcile": can_resolve,
            "can_retry": can_resolve
            and bool(job["active"])
            and job["state"]
            in {
                "PENDING",
                "ENRICHMENT_PENDING",
                "RETRY",
                "REVIEW",
                "FAILED",
                "RUNNING",
            },
        }

    def list(self, job_id: str, *, before_attempt: int | None = None) -> dict[str, Any]:
        if before_attempt is not None and (
            type(before_attempt) is not int or not 1 <= before_attempt <= 2147483647
        ):
            raise ValueError("DSS_COMPUTE_RECONCILIATION_CURSOR_INVALID")
        with self.engine.begin() as connection:
            connection.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            job = self._job(connection, job_id)
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            rows = (
                connection.execute(
                    text("""
                SELECT submission_id,request_id,attempt,state,code,release_digest,
                    request_digest,response_digest,recorded_at,received_at,completed_at
                FROM deep_compute_submission WHERE job_id=:job
                    AND (CAST(:before AS integer) IS NULL OR attempt<:before)
                ORDER BY attempt DESC LIMIT 51
            """),
                    {"job": job_id, "before": before_attempt},
                )
                .mappings()
                .all()
            )
            return {
                "schema_version": 1,
                "job_id": job_id,
                "job_version": job_version(job),
                "items": [self._metadata(dict(row), job, now) for row in rows[:50]],
                "next_before_attempt": rows[49]["attempt"] if len(rows) > 50 else None,
            }

    def details(self, job_id: str, submission_id: str) -> dict[str, Any]:
        identifier = submission_uuid(submission_id)
        with self.engine.begin() as connection:
            connection.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            job = self._job(connection, job_id)
            row = self._submission(connection, job_id, identifier)
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            audit = (
                connection.execute(
                    text("""
                SELECT command_id,action,actor,rationale,recorded_at,response
                FROM deep_compute_reconciliation WHERE submission_id=:submission
            """),
                    {"submission": identifier},
                )
                .mappings()
                .one_or_none()
            )
            resolution = (
                None
                if audit is None
                else {**dict(audit), "recorded_at": iso(audit["recorded_at"])}
            )
            return {
                "schema_version": 1,
                "job_id": job_id,
                "job_version": job_version(job),
                "job_state": job["state"],
                **self._metadata(row, job, now),
                "request_body": bytes(row["request_body"]).decode("utf-8"),
                "request_format": "EXACT_UTF8_BYTES",
                "response_body": None
                if row["response_body"] is None
                else bytes(row["response_body"]).decode("utf-8"),
                "response_format": "CANONICAL_JSON",
                "resolution": resolution,
                "command_ids": {"RETRY": str(uuid4()), "ABANDON": str(uuid4())},
            }

    def command(
        self,
        job_id: str,
        submission_id: str,
        value: dict[str, Any],
        *,
        actor: str,
        command_id: str,
    ) -> dict[str, Any]:
        identifier = submission_uuid(submission_id)
        if (
            set(value)
            != {
                "action",
                "expected_job_version",
                "expected_submission_version",
                "rationale",
            }
            or not isinstance(value.get("action"), str)
            or value.get("action") not in {"RETRY", "ABANDON"}
            or not isinstance(value.get("rationale"), str)
            or not value["rationale"].strip()
            or len(value["rationale"]) > 1000
            or "\x00" in value["rationale"]
            or not isinstance(value.get("expected_job_version"), str)
            or not HASH.fullmatch(value["expected_job_version"])
            or not isinstance(value.get("expected_submission_version"), str)
            or not HASH.fullmatch(value["expected_submission_version"])
            or not actor.strip()
            or len(actor) > 240
            or "\x00" in actor
            or not KEY.fullmatch(command_id)
        ):
            raise ValueError("DSS_COMPUTE_RECONCILIATION_COMMAND_INVALID")
        raw = encode(
            {
                "job_id": job_id,
                "submission_id": str(identifier),
                "actor": actor,
                **value,
            }
        )
        request_digest = digest(raw)
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout='3s'"))
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "deep-screening:compute-command:" + command_id},
            )
            previous = (
                connection.execute(
                    text("""
                SELECT request_digest,response FROM deep_compute_reconciliation
                WHERE command_id=:command
            """),
                    {"command": command_id},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise ReconciliationConflict(
                        "DSS_COMPUTE_RECONCILIATION_IDEMPOTENCY_CONFLICT"
                    )
                return dict(previous["response"])
            job = self._job(connection, job_id, locked=True)
            row = self._submission(connection, job_id, identifier, locked=True)
            if (
                job_version(job) != value["expected_job_version"]
                or submission_version(row) != value["expected_submission_version"]
            ):
                raise ReconciliationConflict("DSS_COMPUTE_RECONCILIATION_VIEW_CHANGED")
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            if live(job, now):
                raise ReconciliationConflict("DSS_COMPUTE_RECONCILIATION_IN_FLIGHT")
            if row["state"] not in PENDING:
                raise ReconciliationConflict(
                    "DSS_COMPUTE_RECONCILIATION_ALREADY_RESOLVED"
                )
            retry = value["action"] == "RETRY"
            if retry and (
                not job["active"]
                or job["state"]
                not in {
                    "PENDING",
                    "ENRICHMENT_PENDING",
                    "RETRY",
                    "REVIEW",
                    "FAILED",
                    "RUNNING",
                }
            ):
                raise ReconciliationConflict(
                    "DSS_COMPUTE_RECONCILIATION_RETRY_NOT_ALLOWED"
                )
            code = "DSS_COMPUTE_RETRY_AUTHORIZED" if retry else "DSS_COMPUTE_ABANDONED"
            connection.execute(
                text("""
                UPDATE deep_compute_submission SET state='RECONCILED',code=:code,
                    completed_at=now() WHERE submission_id=:submission
            """),
                {"submission": identifier, "code": code},
            )
            if job["state"] not in {"COMPLETED", "CANCELLED"}:
                retry_state = (
                    "ENRICHMENT_PENDING" if job["decision"] == "SUITABLE" else "RETRY"
                )
                connection.execute(
                    text("""
                    UPDATE deep_job SET state=:state,error_code=:code,
                        worker_id=NULL,lease_until=NULL,revision=revision+1,
                        finished_at=CASE WHEN :retry THEN NULL ELSE now() END
                    WHERE job_id=:job
                """),
                    {
                        "job": job_id,
                        "state": retry_state if retry else "FAILED",
                        "code": None if retry else code,
                        "retry": retry,
                    },
                )
            current = self._job(connection, job_id)
            resolved = self._submission(connection, job_id, identifier)
            response = {
                "schema_version": 1,
                "command_id": command_id,
                "job_id": job_id,
                "submission_id": str(identifier),
                "action": value["action"],
                "actor": actor,
                "submission_state": resolved["state"],
                "job_state": current["state"],
                "job_version": job_version(current),
                "submission_version": submission_version(resolved),
                "recorded_at": now.isoformat(),
            }
            connection.execute(
                text("""
                INSERT INTO deep_compute_reconciliation(command_id,submission_id,action,
                    actor,rationale,request_body,request_digest,response)
                VALUES (:command,:submission,:action,:actor,:rationale,:raw,:digest,
                    CAST(:response AS jsonb))
            """),
                {
                    "command": command_id,
                    "submission": identifier,
                    "action": value["action"],
                    "actor": actor,
                    "rationale": value["rationale"],
                    "raw": raw,
                    "digest": request_digest,
                    "response": encode(response).decode(),
                },
            )
            return response
