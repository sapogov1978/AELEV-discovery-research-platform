# pyright: reportPrivateUsage=false
"""An audited random initial cohort; all normal triage decisions remain in force."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from typing import cast
from uuid import UUID

from sqlalchemy import text

from .repository import FRONTIER_AUTHORITY, Repository
from .triage import TriageWorker

LOCK = 714260180014
ELIGIBLE = (
    """state='DISCOVERED'
    AND (CAST(:zone AS text)=''
        OR reverse(split_part(reverse(domain_name),'.',1))=:zone)
    AND NOT EXISTS (SELECT 1 FROM domain_delegation d
        WHERE d.domain_name=frontier_item.domain_name AND d.zone_name IN (
            SELECT zone_name FROM zone_snapshot_job
            WHERE state NOT IN ('COMPLETE','FAILED_INTEGRITY')
            UNION SELECT zone_name FROM zone_deferred_delta))
    AND NOT EXISTS (SELECT 1 FROM zone_snapshot_job WHERE zone_name=:zone
        AND state NOT IN ('COMPLETE','FAILED_INTEGRITY'))
    AND NOT EXISTS (SELECT 1 FROM zone_deferred_delta WHERE zone_name=:zone)
"""
    + FRONTIER_AUTHORITY
)


def paused_status(repository: Repository) -> dict[str, object]:
    with repository._engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        desired = connection.execute(
            text("SELECT desired_state FROM process_control WHERE role='triage'")
        ).scalar_one()
        leases = connection.execute(
            text(
                "SELECT count(*) FROM frontier_item WHERE state IN "
                "('RUNNING','EXPLORING') "
                "AND lease_expires_at>=now()"
            )
        ).scalar_one()
        active_steps = connection.execute(
            text("SELECT count(*) FROM frontier_batch WHERE state='RUNNING'")
        ).scalar_one()
    return {
        "owner": "base-screening",
        "desired_state": desired,
        "active_leases": leases,
        "active_steps": active_steps,
        "ready_for_bounded_processing": desired == "PAUSED"
        and leases == 0
        and active_steps == 0,
    }


def run_batch(
    repository: Repository,
    *,
    request_id: str,
    seed: str,
    limit: int,
    actor: str,
    rationale: str,
    worker_factory: Callable[[str, str], TriageWorker],
) -> dict[str, object]:
    request_id, seed = str(UUID(request_id)), str(UUID(seed))
    if (
        isinstance(limit, bool)
        or not 1 <= limit <= 10
        or not 1 <= len(actor.strip()) <= 240
        or not 1 <= len(rationale.strip()) <= 1000
    ):
        raise ValueError("BSS_BATCH_REQUEST_INVALID")
    zone = repository.triage_zone_scope or ""
    request = {
        "seed": seed,
        "limit": limit,
        "actor": actor,
        "rationale": rationale,
        "zone": zone,
    }
    request_digest = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    with repository._engine.connect() as barrier:
        if not barrier.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK}
        ).scalar_one():
            raise ValueError("BSS_BATCH_ALREADY_RUNNING")
        barrier.commit()
        try:
            with repository._engine.begin() as connection:
                previous = (
                    connection.execute(
                        text(
                            "SELECT request_digest,state,selected_ids,result FROM "
                            "frontier_batch WHERE request_id=:id"
                        ),
                        {"id": request_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if previous is not None:
                    if previous["request_digest"] != request_digest:
                        raise ValueError("BSS_BATCH_REQUEST_CONFLICT")
                    return {
                        "request_id": request_id,
                        "state": previous["state"],
                        "selected_ids": previous["selected_ids"],
                        "result": previous["result"],
                        "replayed": False,
                    }
                state = connection.execute(
                    text(
                        "SELECT desired_state FROM process_control WHERE "
                        "role='triage' FOR UPDATE"
                    )
                ).scalar_one()
                busy = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM frontier_item WHERE state IN "
                        "('RUNNING','EXPLORING') AND lease_expires_at>=now()) OR "
                        "EXISTS(SELECT 1 FROM frontier_batch WHERE state='RUNNING')"
                    )
                ).scalar_one()
                if state != "PAUSED" or busy:
                    raise ValueError("BSS_BATCH_REQUIRES_DRAINED_PAUSE")
                params = {
                    "zone": zone,
                    "domain_name_scope": None,
                    "seed": seed,
                    "limit": limit,
                }
                eligible = connection.execute(
                    text(f"SELECT count(*) FROM frontier_item WHERE {ELIGIBLE}"), params
                ).scalar_one()
                chosen = list(
                    connection.execute(
                        text(
                            f"SELECT frontier_id FROM frontier_item WHERE {ELIGIBLE} "
                            "ORDER BY md5(:seed || ':' || frontier_id),frontier_id "
                            "LIMIT :limit"
                        ),
                        params,
                    ).scalars()
                )
                connection.execute(
                    text(
                        "INSERT INTO "
                        "frontier_batch(request_id,seed,actor,rationale,request_digest,eligible_count,selected_ids,state)"
                        " "
                        "VALUES(:id,:seed,:actor,:rationale,:digest,:count,CAST(:chosen"
                        " AS jsonb),'RUNNING')"
                    ),
                    {
                        "id": request_id,
                        "seed": seed,
                        "actor": actor,
                        "rationale": rationale,
                        "digest": request_digest,
                        "count": eligible,
                        "chosen": json.dumps(chosen),
                    },
                )
            # Chosen IDs/seed are committed before constructing any network client.
            outcomes: list[dict[str, object]] = []
            error = None
            for identifier in chosen:
                worker = None
                try:
                    worker = worker_factory(cast(str, identifier), request_id)
                    attempted = worker.run_once()
                    with repository._engine.connect() as connection:
                        row = dict(
                            connection.execute(
                                text(
                                    "SELECT frontier_id,state,attempt_count FROM "
                                    "frontier_item WHERE frontier_id=:id"
                                ),
                                {"id": identifier},
                            )
                            .mappings()
                            .one()
                        )
                    outcomes.append({**row, "claimed": attempted})
                except Exception:
                    error = "BSS_BATCH_RUNTIME_UNAVAILABLE"
                    break
                finally:
                    if worker is not None:
                        worker.close()
            state = "COMPLETED" if error is None else "INCOMPLETE"
            result = {
                "outcomes": outcomes,
                "error_code": error,
                "processing_enabled": False,
                "automatic_positive_claimed": False,
            }
            with repository._engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE frontier_batch SET state=:state,result=CAST(:result "
                        "AS jsonb),finished_at=now() WHERE request_id=:id"
                    ),
                    {"id": request_id, "state": state, "result": json.dumps(result)},
                )
            return {
                "request_id": request_id,
                "state": state,
                "seed": seed,
                "eligible_count": eligible,
                "selected_ids": chosen,
                "result": result,
                "replayed": False,
            }
        finally:
            barrier.rollback()
            barrier.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
            barrier.commit()


def main() -> None:
    from .contract_artifact import verify_contract_artifact
    from .environment import getenv, require_setting
    from .runtime import _triage_worker, _validate_database_transport

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--request-id")
    parser.add_argument("--seed", help="UUID persisted with the chosen initial cohort")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--actor")
    parser.add_argument("--rationale")
    args = parser.parse_args()
    if not args.check_only and not all(
        (args.request_id, args.seed, args.actor, args.rationale)
    ):
        parser.error("batch requires --request-id, --seed, --actor and --rationale")
    verify_contract_artifact()
    url = require_setting("AELEV_BSS_DATABASE_URL")
    _validate_database_transport(url)
    repository = Repository(
        url,
        handoff_enabled=getenv("AELEV_BSS_HANDOFF_ENABLED", "false").lower() == "true",
        triage_zone_scope=getenv("AELEV_BSS_TRIAGE_ZONE_SCOPE", "")
        .strip()
        .lower()
        .lstrip("."),
    )
    try:
        repository.verify_schema()
        if args.check_only:
            value = paused_status(repository)
            print(json.dumps(value))
            if value["ready_for_bounded_processing"] is not True:
                raise SystemExit(2)
            return
        result = run_batch(
            repository,
            request_id=args.request_id,
            seed=args.seed,
            limit=args.limit,
            actor=args.actor,
            rationale=args.rationale,
            worker_factory=lambda identifier, request: _triage_worker(
                repository,
                worker_id="batch:" + request,
                frontier_id_scope=identifier,
                batch_request_id=request,
            ),
        )
        print(json.dumps(result))
    finally:
        repository.close()


if __name__ == "__main__":
    main()
