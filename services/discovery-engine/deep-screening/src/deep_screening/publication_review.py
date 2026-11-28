"""Opt-in acceptance checkpoint for exact immutable outgoing owner packets."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from .contracts import digest, encode


def register(
    connection: Connection, request_id: str, job_id: str, actor: str, rationale: str
) -> str:
    review_id = str(uuid4())
    connection.execute(
        text("""INSERT INTO deep_publication_review(
            review_id,step_request_id,job_id,state,actor_id,rationale)
            VALUES(:review,:request,:job,'AWAITING_RESULT',:actor,:reason)"""),
        {
            "review": review_id,
            "request": request_id,
            "job": job_id,
            "actor": actor,
            "reason": rationale,
        },
    )
    return review_id


def bind_result(
    connection: Connection,
    worker_id: str,
    job_id: str,
    package_id: str | None = None,
    event_id: str | None = None,
    payload: bytes | None = None,
) -> None:
    """Run inside the ordinary result/package/outbox transaction."""
    if not worker_id.startswith("single-step:"):
        return
    request_id = str(UUID(worker_id.removeprefix("single-step:")))
    connection.execute(
        text("""UPDATE deep_publication_review SET state=:state,
            package_id=:package,event_id=:event,payload_digest=:digest
            WHERE step_request_id=:request AND job_id=:job
            AND state='AWAITING_RESULT'"""),
        {
            "state": "PENDING" if payload is not None else "NOT_REQUIRED",
            "package": package_id,
            "event": event_id,
            "digest": digest(payload) if payload is not None else None,
            "request": request_id,
            "job": job_id,
        },
    )


def snapshot(engine: Engine, review_id: str) -> dict[str, object]:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text("""SELECT r.*,o.payload,o.published_at,p.revoked_at
                FROM deep_publication_review r
                LEFT JOIN deep_outbox o ON o.event_id=r.event_id
                LEFT JOIN deep_package p ON p.package_id=r.package_id
                WHERE r.review_id=:review"""),
                {"review": str(UUID(review_id))},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise ValueError("DSS_PUBLICATION_REVIEW_NOT_FOUND")
    result: dict[str, object] = {}
    for key, value in row.items():
        if key == "payload":
            if value is not None:
                raw = bytes(value)
                if digest(raw) != row["payload_digest"]:
                    raise ValueError("DSS_PUBLICATION_REVIEW_PAYLOAD_CHANGED")
                result["package_payload"] = json.loads(raw)
        elif isinstance(value, datetime):
            result[key] = value.isoformat()
        elif isinstance(value, UUID):
            result[key] = str(value)
        else:
            result[key] = value
    return result


def decide(
    engine: Engine,
    review_id: str,
    *,
    action: str,
    expected_payload_digest: str,
    command_id: str,
    actor: str,
    rationale: str,
) -> dict[str, object]:
    review_id, command_id = str(UUID(review_id)), str(UUID(command_id))
    if (
        action not in {"APPROVE", "REJECT"}
        or not actor.strip()
        or len(actor) > 240
        or not rationale.strip()
        or len(rationale) > 1000
    ):
        raise ValueError("DSS_PUBLICATION_REVIEW_COMMAND_INVALID")
    request_digest = digest(
        encode(
            {
                "review_id": review_id,
                "action": action,
                "expected_payload_digest": expected_payload_digest,
                "actor": actor,
                "rationale": rationale,
            }
        )
    )
    with engine.begin() as connection:
        row = (
            connection.execute(
                text("""SELECT r.*,o.payload,o.published_at,p.revoked_at,a.active
                FROM deep_publication_review r
                JOIN deep_outbox o ON o.event_id=r.event_id
                JOIN deep_package p ON p.package_id=r.package_id
                JOIN deep_acceptance a ON a.acceptance_id=p.acceptance_id
                WHERE r.review_id=:review FOR UPDATE OF r,p"""),
                {"review": review_id},
            )
            .mappings()
            .one_or_none()
        )
        previous = (
            connection.execute(
                text(
                    "SELECT request_digest,response "
                    "FROM deep_publication_review_command "
                    "WHERE command_id=:command"
                ),
                {"command": command_id},
            )
            .mappings()
            .one_or_none()
        )
        if previous is not None:
            if previous["request_digest"] != request_digest:
                raise ValueError("DSS_PUBLICATION_REVIEW_IDEMPOTENCY_CONFLICT")
            return dict(previous["response"])
        if row is None or row["state"] != "PENDING" or row["published_at"] is not None:
            raise ValueError("DSS_PUBLICATION_REVIEW_STATE_CONFLICT")
        if (
            row["payload_digest"] != expected_payload_digest
            or digest(bytes(row["payload"])) != expected_payload_digest
        ):
            raise ValueError("DSS_PUBLICATION_REVIEW_PAYLOAD_CHANGED")
        if action == "APPROVE" and (not row["active"] or row["revoked_at"] is not None):
            raise ValueError("DSS_PUBLICATION_REVIEW_ADMISSION_REVOKED")
        state = "APPROVED" if action == "APPROVE" else "REJECTED"
        connection.execute(
            text("""UPDATE deep_publication_review SET state=:state,decided_at=now()
                WHERE review_id=:review"""),
            {"state": state, "review": review_id},
        )
        if action == "REJECT":
            connection.execute(
                text("""UPDATE deep_package SET revoked_at=coalesce(revoked_at,now())
                    WHERE package_id=:package"""),
                {"package": row["package_id"]},
            )
        response: dict[str, object] = {
            "review_id": review_id,
            "state": state,
            "package_id": row["package_id"],
            "event_id": row["event_id"],
            "payload_digest": expected_payload_digest,
            "model_decision_modified": False,
        }
        connection.execute(
            text("""INSERT INTO deep_publication_review_command(
                command_id,review_id,request_digest,action,actor_id,rationale,response)
                VALUES(:command,:review,:digest,:action,:actor,:reason,
                    CAST(:response AS jsonb))"""),
            {
                "command": command_id,
                "review": review_id,
                "digest": request_digest,
                "action": action,
                "actor": actor,
                "reason": rationale,
                "response": encode(response).decode(),
            },
        )
        return response


def main() -> None:
    from .storage import Repository, database_url

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["show", "approve", "reject"])
    parser.add_argument("--review-id", required=True)
    parser.add_argument("--expected-payload-digest")
    parser.add_argument("--command-id")
    parser.add_argument("--actor")
    parser.add_argument("--rationale")
    args = parser.parse_args()
    repository = Repository(database_url())
    repository.verify_schema()
    if args.action == "show":
        result = snapshot(repository.engine, args.review_id)
    else:
        if not all(
            (args.expected_payload_digest, args.command_id, args.actor, args.rationale)
        ):
            parser.error(
                "decision requires exact digest, command id, actor and rationale"
            )
        result = decide(
            repository.engine,
            args.review_id,
            action="APPROVE" if args.action == "approve" else "REJECT",
            expected_payload_digest=args.expected_payload_digest,
            command_id=args.command_id,
            actor=args.actor,
            rationale=args.rationale,
        )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
