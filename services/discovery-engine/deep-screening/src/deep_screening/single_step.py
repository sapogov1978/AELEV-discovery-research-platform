"""Execute one exact admitted job without resuming the general worker."""

from __future__ import annotations

import argparse
import json
from typing import cast
from uuid import UUID

from sqlalchemy import Connection, text

from .contracts import SHA256, digest, encode
from .model_connector import ModelConnector
from .publication_review import register as register_review
from .publication_review import snapshot as review_snapshot
from .research import GatewayClient
from .storage import Repository, database_url
from .user_policy_binding import bind_user_target, read_user_policy_binding
from .worker import run_once

LOCK = 714260180013


def _user_request(
    enabled: bool,
    target_url: str | None,
    policy_ref: str | None,
    review_before_publish: bool,
) -> dict[str, str] | None:
    if not enabled:
        if target_url is not None or policy_ref is not None:
            raise ValueError("DSS_SINGLE_STEP_USER_REQUEST_INVALID")
        return None
    if (
        not review_before_publish
        or target_url is None
        or not 1 <= len(target_url) <= 4096
        or target_url != target_url.strip()
        or policy_ref is None
        or not SHA256.fullmatch(policy_ref)
    ):
        raise ValueError("DSS_SINGLE_STEP_USER_REQUEST_INVALID")
    return {"target_url": target_url, "policy_ref": policy_ref}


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


def _active_research(connection: Connection, job_id: str) -> bool:
    """An unfinished session is distinct from an unresolved paid request."""
    return bool(
        connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM deep_research_session r "
                "JOIN deep_job j USING(job_id) WHERE r.job_id=:job "
                "AND r.state='ACTIVE' AND r.selection_source='MODEL' "
                "AND r.selection_id IS NULL AND j.state IN "
                "('PENDING','RUNNING') "
                "AND NOT EXISTS(SELECT 1 FROM deep_operator_guidance g "
                "WHERE g.job_id=j.job_id))"
            ),
            {"job": job_id},
        ).scalar_one()
    )


def _finalize_failed_audit(
    connection: Connection,
    request_id: str,
    job_id: str,
    request_digest: str,
    value: object,
) -> dict[str, object] | None:
    """Finish an old incremental audit without replaying its failed worker."""
    if not isinstance(value, dict):
        return None
    saved = cast(dict[str, object], value)
    if (
        saved.get("research_in_progress") is not True
        or saved.get("genuine_positive_candidate") is not False
        or saved.get("user_confirmation_required") is not False
        or saved.get("genuine_user_positive_candidate") is True
    ):
        return None
    control = connection.execute(
        text(
            "SELECT desired_state FROM deep_process_control "
            "WHERE role='worker' FOR UPDATE"
        )
    ).scalar_one()
    if control != "PAUSED":
        return None
    current = (
        connection.execute(
            text(
                "SELECT request_digest,state FROM deep_single_step "
                "WHERE request_id=:request AND job_id=:job FOR UPDATE"
            ),
            {"request": request_id, "job": job_id},
        )
        .mappings()
        .one()
    )
    if current["request_digest"] != request_digest or current["state"] != "RUNNING":
        raise ValueError("DSS_SINGLE_STEP_REQUEST_CONFLICT")
    row = (
        connection.execute(
            text(
                "SELECT j.job_id,j.state,j.decision,j.result,j.error_code "
                "FROM deep_job j WHERE j.job_id=:job AND j.state='RETRY' "
                "AND j.error_code IS NOT NULL AND j.worker_id IS NULL "
                "AND j.lease_until IS NULL AND EXISTS(SELECT 1 FROM "
                "deep_research_session r WHERE r.job_id=j.job_id "
                "AND r.state='ACTIVE' AND r.selection_source='MODEL' "
                "AND r.selection_id IS NULL) AND NOT EXISTS(SELECT 1 FROM "
                "deep_compute_submission s WHERE s.job_id=j.job_id "
                "AND s.state IN ('SENDING','RECEIVED','UNKNOWN')) FOR UPDATE OF j"
            ),
            {"job": job_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    result = {
        **saved,
        "job": dict(row),
        "research_in_progress": False,
        "audit_finalized_without_dispatch": True,
    }
    connection.execute(
        text(
            "UPDATE deep_single_step SET state='INCOMPLETE',finished_at=now(),"
            "result=CAST(:result AS jsonb) WHERE request_id=:request "
            "AND request_digest=:digest AND state='RUNNING'"
        ),
        {
            "request": request_id,
            "digest": request_digest,
            "result": encode(result).decode(),
        },
    )
    return {
        "request_id": request_id,
        "state": "INCOMPLETE",
        "result": result,
        "replayed": False,
    }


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
    *,
    review_before_publish: bool = False,
    user_target: bool = False,
    target_url: str | None = None,
    policy_ref: str | None = None,
) -> dict[str, object]:
    request_id = str(UUID(request_id))
    if (
        not 1 <= len(job_id) <= 160
        or not 1 <= len(actor.strip()) <= 240
        or not 1 <= len(rationale.strip()) <= 1000
    ):
        raise ValueError("DSS_SINGLE_STEP_REQUEST_INVALID")
    user_request = _user_request(
        user_target, target_url, policy_ref, review_before_publish
    )
    request_value: dict[str, object] = {
        "job_id": job_id,
        "actor": actor,
        "rationale": rationale,
    }
    if review_before_publish:
        request_value["review_before_publish"] = True
    if user_request is not None:
        request_value["user_target"] = user_request
    request_digest = digest(encode(request_value))
    review_id: str | None = None
    user_context: dict[str, object] | None = None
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
                resuming = False
                if previous is not None:
                    if previous["request_digest"] != request_digest:
                        raise ValueError("DSS_SINGLE_STEP_REQUEST_CONFLICT")
                    resuming = previous["state"] == "RUNNING" and _active_research(
                        connection, job_id
                    )
                    if not resuming:
                        if previous["state"] == "RUNNING":
                            finalized = _finalize_failed_audit(
                                connection,
                                request_id,
                                job_id,
                                request_digest,
                                previous["result"],
                            )
                            if finalized is not None:
                                return finalized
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
                        "deep_single_step WHERE state='RUNNING' "
                        "AND request_id<>CAST(:request AS uuid))"
                    ),
                    {"request": request_id},
                ).scalar_one()
                eligible = (
                    True
                    if user_request is not None
                    else connection.execute(
                        text(
                            "SELECT EXISTS(SELECT 1 FROM deep_job j "
                            "JOIN deep_acceptance a USING(acceptance_id) "
                            "WHERE j.job_id=:job AND a.active AND "
                            "a.admission_source='ADVANCE_SCREENING' AND NOT "
                            "a.override_previous_stages AND (j.state IN "
                            "('PENDING','ENRICHMENT_PENDING','RETRY') OR "
                            "(:resuming AND j.state='RUNNING' "
                            "AND j.lease_until<now())) AND NOT "
                            "EXISTS(SELECT 1 FROM deep_operator_guidance g WHERE "
                            "g.job_id=j.job_id) AND NOT EXISTS(SELECT 1 FROM "
                            "deep_compute_submission s WHERE s.job_id=j.job_id AND "
                            "s.state IN ('SENDING','RECEIVED','UNKNOWN')))"
                        ),
                        {"job": job_id, "resuming": resuming},
                    ).scalar_one()
                )
                if state != "PAUSED" or busy:
                    raise ValueError("DSS_SINGLE_STEP_REQUIRES_DRAINED_PAUSE")
                if not eligible:
                    raise ValueError("DSS_SINGLE_STEP_AUTOMATIC_JOB_NOT_ELIGIBLE")
                if resuming:
                    # Only the same audited command may recover an expired
                    # lease. A pending/unknown submission is never replayed.
                    resumable = connection.execute(
                        text(
                            "SELECT EXISTS(SELECT 1 FROM deep_job j "
                            "JOIN deep_acceptance a USING(acceptance_id) "
                            "WHERE j.job_id=:job AND a.active AND "
                            "(j.state IN ('PENDING','ENRICHMENT_PENDING','RETRY') "
                            "OR (j.state='RUNNING' AND j.lease_until<now())) "
                            "AND NOT EXISTS(SELECT 1 FROM deep_compute_submission s "
                            "WHERE s.job_id=j.job_id AND "
                            "s.state IN ('SENDING','RECEIVED','UNKNOWN')))"
                        ),
                        {"job": job_id},
                    ).scalar_one()
                    if not resumable:
                        raise ValueError("DSS_SINGLE_STEP_RESEARCH_NOT_RESUMABLE")
                    if user_request is not None:
                        user_context = read_user_policy_binding(connection, job_id)
                        if user_context is None or any(
                            user_context[key] != value
                            for key, value in user_request.items()
                        ):
                            raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
                    if review_before_publish:
                        stored_review = connection.execute(
                            text(
                                "SELECT review_id FROM deep_publication_review "
                                "WHERE step_request_id=:request AND job_id=:job "
                                "AND state='AWAITING_RESULT'"
                            ),
                            {"request": request_id, "job": job_id},
                        ).scalar_one_or_none()
                        if stored_review is None:
                            raise ValueError("DSS_RESEARCH_PUBLICATION_HOLD_LOST")
                        review_id = str(stored_review)
                    connection.execute(
                        text(
                            "UPDATE deep_job SET state='PENDING',worker_id=NULL,"
                            "lease_until=NULL,revision=revision+1 WHERE job_id=:job "
                            "AND state='RUNNING' AND lease_until<now()"
                        ),
                        {"job": job_id},
                    )
                else:
                    connection.execute(
                        text(
                            "INSERT INTO deep_single_step("
                            "request_id,job_id,actor,rationale,request_digest,state)"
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
                if user_request is not None and not resuming:
                    user_context = bind_user_target(
                        connection,
                        job_id=job_id,
                        target_url=user_request["target_url"],
                        policy_ref=user_request["policy_ref"],
                        request_id=request_id,
                        actor=actor,
                        rationale=rationale,
                    )
                if review_before_publish and not resuming:
                    review_id = register_review(
                        connection, request_id, job_id, actor, rationale
                    )
            # The durable audit/optional hold precedes all external work.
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
                in_progress = _active_research(connection, job_id)
                step_state = (
                    "COMPLETED"
                    if completed
                    else "RUNNING" if in_progress else "INCOMPLETE"
                )
                result = {
                    "job": row,
                    "error_code": error,
                    "processing_enabled": False,
                    "user_confirmation_required": positive,
                    "genuine_positive_candidate": positive,
                    "research_in_progress": in_progress,
                }
                if user_context is not None:
                    result["genuine_positive_candidate"] = False
                    result["genuine_user_positive_candidate"] = positive
                    result["admission_source"] = "USER_RESEARCH_TARGET"
                    result["user_target_context"] = user_context
                if review_id is not None:
                    result["publication_review"] = review_snapshot(
                        repository.engine, review_id
                    )
                connection.execute(
                    text(
                        "UPDATE deep_single_step SET state=:state,result=CAST(:result"
                        " AS jsonb),finished_at=CASE WHEN :in_progress "
                        "THEN NULL ELSE now() END WHERE request_id=:id"
                    ),
                    {
                        "id": request_id,
                        "state": step_state,
                        "in_progress": in_progress,
                        "result": encode(result).decode(),
                    },
                )
                return {
                    "request_id": request_id,
                    "state": step_state,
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
    parser.add_argument("--review-before-publish", action="store_true")
    parser.add_argument("--user-target", action="store_true")
    parser.add_argument("--target-url")
    parser.add_argument("--policy-ref")
    parser.add_argument("--request-id")
    parser.add_argument("--job-id")
    parser.add_argument("--actor")
    parser.add_argument("--rationale")
    args = parser.parse_args()
    if not args.check_only and not all(
        (args.request_id, args.job_id, args.actor, args.rationale)
    ):
        parser.error("step requires --request-id, --job-id, --actor and --rationale")
    if args.check_only and (
        args.user_target or args.target_url is not None or args.policy_ref is not None
    ):
        parser.error("--check-only cannot select a USER target")
    try:
        _user_request(
            args.user_target,
            args.target_url,
            args.policy_ref,
            args.review_before_publish,
        )
    except ValueError as error:
        parser.error(str(error))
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
                    review_before_publish=args.review_before_publish,
                    user_target=args.user_target,
                    target_url=args.target_url,
                    policy_ref=args.policy_ref,
                )
            )
        )
    finally:
        repository.engine.dispose()


if __name__ == "__main__":
    main()
