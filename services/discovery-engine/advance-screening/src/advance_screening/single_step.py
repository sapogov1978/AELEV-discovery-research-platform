"""Execute exactly one audited site while the general worker stays PAUSED."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from .compute_provider import OpaqueComputeProvider
from .environment import database_url, require_setting
from .repository import Repository
from .worker import Worker

LOCK = 714260180012


def paused_status(repository: Repository) -> dict[str, object]:
    with repository.engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        desired = connection.execute(
            text("SELECT desired_state FROM process_control WHERE role='worker'")
        ).scalar_one()
        leases = connection.execute(
            text(
                "SELECT count(*) FROM stage_job WHERE state='RUNNING' AND "
                "lease_until>=now()"
            )
        ).scalar_one()
        active_steps = connection.execute(
            text(
                "SELECT count(*) FROM stage_single_step WHERE state='RUNNING' AND "
                "lease_until>=now()"
            )
        ).scalar_one()
    return {
        "owner": "advance-screening",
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
    worker: Worker,
    *,
    target_job_id: str | None = None,
) -> dict[str, object]:
    UUID(request_id)
    if target_job_id is not None and not 1 <= len(target_job_id) <= 160:
        raise ValueError("ASC_SINGLE_STEP_JOB_ID_INVALID")
    if repository.mode != "SERVICE":
        raise ValueError("ASC_SINGLE_STEP_REQUIRES_SERVICE")
    with repository.engine.connect() as barrier:
        if not barrier.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK}
        ).scalar_one():
            raise ValueError("ASC_SINGLE_STEP_ALREADY_RUNNING")
        barrier.commit()
        try:
            with repository.engine.begin() as connection:
                connection.execute(
                    text("""
                    UPDATE stage_single_step SET state='ABORTED',
                        finished_at=now(),error_code='ASC_SINGLE_STEP_EXPIRED'
                    WHERE state='RUNNING' AND lease_until<now()
                """)
                )
                previous = (
                    connection.execute(
                        text(
                            "SELECT state,job_id,error_code FROM stage_single_step "
                            "WHERE request_id=:id"
                        ),
                        {"id": request_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if previous is not None:
                    return dict(previous)
                state = connection.execute(
                    text(
                        "SELECT desired_state FROM process_control "
                        "WHERE role='worker' FOR UPDATE"
                    )
                ).scalar_one()
                busy = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM stage_job "
                        "WHERE state='RUNNING' AND lease_until>=now())"
                    )
                ).scalar_one()
                if state != "PAUSED" or busy:
                    raise ValueError("ASC_SINGLE_STEP_REQUIRES_DRAINED_PAUSE")
                connection.execute(
                    text(
                        "INSERT INTO stage_single_step("
                        "request_id,actor,state,model_digest,lease_until) "
                        "VALUES(:id,'advance-screening-deployment','RUNNING',"
                        ":model,now()+interval '120 seconds')"
                    ),
                    {"id": request_id, "model": worker.model_digest},
                )
            job_id = None
            try:
                worker.screener = OpaqueComputeProvider(
                    worker.model_path, worker.model_digest
                )
                worker.screener.ready()
                lease = worker.queue.claim(
                    worker.worker_id,
                    worker.screener.bundle_digest,
                    job_id=target_job_id,
                    policy_refs=worker.screener.policy_refs,
                )
                if lease is None:
                    state = "EMPTY"
                    job_id = None
                else:
                    job_id = lease.job_id
                    with repository.engine.begin() as connection:
                        connection.execute(
                            text(
                                "UPDATE stage_single_step SET job_id=:job "
                                "WHERE request_id=:id"
                            ),
                            {"job": job_id, "id": request_id},
                        )
                    state = (
                        "COMPLETED"
                        if worker.execute(lease, step_id=request_id)
                        else "FAILED"
                    )
                error = (
                    None if state != "FAILED" else "ASC_SINGLE_STEP_DID_NOT_COMPLETE"
                )
            except Exception:
                state, error = (
                    "FAILED",
                    "ASC_SINGLE_STEP_RUNTIME_UNAVAILABLE",
                )
            with repository.engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE stage_single_step SET state=:state,"
                        "finished_at=now(),lease_until=NULL,error_code=:error "
                        "WHERE request_id=:id"
                    ),
                    {"id": request_id, "state": state, "error": error},
                )
            return {
                "state": state,
                "job_id": job_id,
                "error_code": error,
                "processing_enabled": False,
            }
        finally:
            barrier.rollback()
            barrier.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
            barrier.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--request-id")
    parser.add_argument("--job-id", help="Only this eligible job; never take another")
    arguments = parser.parse_args()
    if not arguments.check_only and not arguments.request_id:
        parser.error("step requires --request-id")
    repository = Repository(database_url(), mode=require_setting("AELEV_ASC_MODE"))
    try:
        repository.verify_schema()
        if arguments.check_only:
            value = paused_status(repository)
            print(json.dumps(value))
            if value["ready_for_bounded_processing"] is not True:
                raise SystemExit(2)
            return
        worker = Worker(
            repository,
            Path(require_setting("AELEV_ASC_MODEL_FILE")),
            require_setting("AELEV_ASC_MODEL_DIGEST"),
            loader=OpaqueComputeProvider,
        )
        result = step(
            repository, arguments.request_id, worker, target_job_id=arguments.job_id
        )
        sys.stdout.write(json.dumps(result) + "\n")
    finally:
        repository.close()


if __name__ == "__main__":
    main()
