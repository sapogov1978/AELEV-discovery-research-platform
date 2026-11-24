"""Execute one exact automatic job without resuming the general worker."""

from __future__ import annotations

import argparse
import json
from typing import cast
from uuid import UUID

from sqlalchemy import text

from .contracts import digest, encode
from .model_connector import ModelConnector
from .research import GatewayClient
from .storage import Repository, database_url
from .worker import run_once

LOCK = 714260180013


def automatic_completion(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    output = cast(dict[str, object], value)
    selection, enrichment = output.get("selection"), output.get("enrichment")
    if not isinstance(selection, dict) or not isinstance(enrichment, dict):
        return False
    return (
        cast(dict[str, object], selection).get("source") == "MODEL"
        and cast(dict[str, object], enrichment).get("source") == "MODEL"
        and cast(dict[str, object], enrichment).get("state") == "COMPLETED"
    )


def paused_status(repository: Repository) -> dict[str, object]:
    with repository.engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        desired = connection.execute(
            text("SELECT desired_state FROM deep_process_control WHERE role='worker'")
        ).scalar_one()
        leases = connection.execute(
            text(
                "SELECT count(*) FROM deep_job WHERE state='RUNNING' AND "
                "lease_until>=now()"
            )
        ).scalar_one()
        active_steps = connection.execute(
            text("SELECT count(*) FROM deep_single_step WHERE state='RUNNING'")
        ).scalar_one()
    return {
        "owner": "deep-screening",
        "desired_state": desired,
        "active_leases": leases,
        "active_steps": active_steps,
        "ready_for_bounded_processing": desired == "PAUSED"
        and leases == 0
        and active_steps == 0,
    }


def step(
    repository: Repository,
    request_id: str,
    job_id: str,
    actor: str,
    rationale: str,
    connector: ModelConnector,
    gateway: GatewayClient,
) -> dict[str, object]:
    request_id = str(UUID(request_id))
    if (
        not 1 <= len(job_id) <= 160
        or not 1 <= len(actor.strip()) <= 240
        or not 1 <= len(rationale.strip()) <= 1000
    ):
        raise ValueError("DSS_SINGLE_STEP_REQUEST_INVALID")
    request_digest = digest(
        encode({"job_id": job_id, "actor": actor, "rationale": rationale})
    )
    with repository.engine.connect() as barrier:
        if not barrier.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK}
        ).scalar_one():
            raise ValueError("DSS_SINGLE_STEP_ALREADY_RUNNING")
        barrier.commit()
        try:
            with repository.engine.begin() as connection:
                previous = (
                    connection.execute(
                        text(
                            "SELECT request_digest,state,result FROM deep_single_step"
                            " WHERE request_id=:id"
                        ),
                        {"id": request_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if previous is not None:
                    if previous["request_digest"] != request_digest:
                        raise ValueError("DSS_SINGLE_STEP_REQUEST_CONFLICT")
                    return {
                        "request_id": request_id,
                        "state": previous["state"],
                        "result": previous["result"],
                        "replayed": False,
                    }
                state = connection.execute(
                    text(
                        "SELECT desired_state FROM deep_process_control WHERE "
                        "role='worker' FOR UPDATE"
                    )
                ).scalar_one()
                busy = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_job WHERE state='RUNNING' "
                        "AND lease_until>=now()) OR EXISTS(SELECT 1 FROM "
                        "deep_single_step WHERE state='RUNNING')"
                    )
                ).scalar_one()
                eligible = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_job j JOIN deep_acceptance "
                        "a USING(acceptance_id) WHERE j.job_id=:job AND a.active AND "
                        "a.admission_source='ADVANCE_SCREENING' AND NOT "
                        "a.override_previous_stages AND j.state IN "
                        "('PENDING','ENRICHMENT_PENDING','RETRY') AND NOT "
                        "EXISTS(SELECT 1 FROM deep_operator_guidance g WHERE "
                        "g.job_id=j.job_id) AND NOT EXISTS(SELECT 1 FROM "
                        "deep_compute_submission s WHERE s.job_id=j.job_id AND "
                        "s.state IN ('SENDING','RECEIVED','UNKNOWN')))"
                    ),
                    {"job": job_id},
                ).scalar_one()
                if state != "PAUSED" or busy:
                    raise ValueError("DSS_SINGLE_STEP_REQUIRES_DRAINED_PAUSE")
                if not eligible:
                    raise ValueError("DSS_SINGLE_STEP_AUTOMATIC_JOB_NOT_ELIGIBLE")
                connection.execute(
                    text(
                        "INSERT INTO "
                        "deep_single_step(request_id,job_id,actor,rationale,request_digest,state)"
                        " VALUES(:id,:job,:actor,:rationale,:digest,'RUNNING')"
                    ),
                    {
                        "id": request_id,
                        "job": job_id,
                        "actor": actor,
                        "rationale": rationale,
                        "digest": request_digest,
                    },
                )
            # The durable audit above precedes research, model status and inference.
            error = None
            try:
                run_once(
                    repository,
                    connector,
                    gateway,
                    "single-step:" + request_id,
                    target_job_id=job_id,
                    step_id=request_id,
                )
            except Exception:
                error = "DSS_SINGLE_STEP_RUNTIME_UNAVAILABLE"
            with repository.engine.begin() as connection:
                row = dict(
                    connection.execute(
                        text(
                            "SELECT job_id,state,decision,result,error_code FROM "
                            "deep_job WHERE job_id=:job"
                        ),
                        {"job": job_id},
                    )
                    .mappings()
                    .one()
                )
                # A concurrent manual decision must never become an automatic
                # completion or a counted positive for this exact invocation.
                automatic = automatic_completion(row["result"])
                completed = row["state"] == "COMPLETED" and automatic
                positive = completed and row["decision"] == "SUITABLE"
                result = {
                    "job": row,
                    "error_code": error,
                    "processing_enabled": False,
                    "user_confirmation_required": positive,
                    "genuine_positive_candidate": positive,
                }
                connection.execute(
                    text(
                        "UPDATE deep_single_step SET state=:state,result=CAST(:result"
                        " AS jsonb),finished_at=now() WHERE request_id=:id"
                    ),
                    {
                        "id": request_id,
                        "state": "COMPLETED" if completed else "INCOMPLETE",
                        "result": encode(result).decode(),
                    },
                )
                return {
                    "request_id": request_id,
                    "state": "COMPLETED" if completed else "INCOMPLETE",
                    "result": result,
                    "replayed": False,
                }
        finally:
            barrier.rollback()
            barrier.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
            barrier.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--request-id")
    parser.add_argument("--job-id")
    parser.add_argument("--actor")
    parser.add_argument("--rationale")
    args = parser.parse_args()
    if not args.check_only and not all(
        (args.request_id, args.job_id, args.actor, args.rationale)
    ):
        parser.error("step requires --request-id, --job-id, --actor and --rationale")
    repository = Repository(database_url())
    try:
        repository.verify_schema()
        if args.check_only:
            value = paused_status(repository)
            print(json.dumps(value))
            if value["ready_for_bounded_processing"] is not True:
                raise SystemExit(2)
            return
        print(
            json.dumps(
                step(
                    repository,
                    args.request_id,
                    args.job_id,
                    args.actor,
                    args.rationale,
                    ModelConnector.environment(),
                    GatewayClient.environment(),
                )
            )
        )
    finally:
        repository.engine.dispose()


if __name__ == "__main__":
    main()
