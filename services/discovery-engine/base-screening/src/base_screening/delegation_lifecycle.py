# pyright: reportPrivateUsage=false
"""Owner-local projection and cancellation for Zone Ingestion domain changes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from aelev_contracts.validation import validate_event
from sqlalchemy import text

if TYPE_CHECKING:
    from base_screening.repository import Repository


def accept_lifecycle(repository: Repository, raw: bytes) -> None:
    event = cast(dict[str, Any], json.loads(raw))
    validate_event("DomainDelegationLifecycleChanged", event)
    if event["source"] != "urn:aelev:zone-ingestion":
        raise ValueError("INVALID_DELEGATION_LIFECYCLE_PRODUCER")
    data = cast(dict[str, Any], event["data"])
    with repository._engine.begin() as connection:
        current = (
            connection.execute(
                text(
                    "SELECT * FROM domain_delegation_lifecycle "
                    "WHERE domain_name=:domain FOR UPDATE"
                ),
                {"domain": data["domain_name"]},
            )
            .mappings()
            .one_or_none()
        )
        generation = int(data["delegation_generation"])
        if (
            current is not None
            and generation == int(current["delegation_generation"])
            and (
                current["state"] != data["state"]
                or current["zone_name"] != data["zone_name"]
                or current["zone_revision_id"] != data["zone_revision_id"]
            )
        ):
            raise ValueError("DELEGATION_LIFECYCLE_GENERATION_CONFLICT")
        if current is not None and generation <= int(current["delegation_generation"]):
            return
        connection.execute(
            text(
                """
INSERT INTO domain_delegation_lifecycle(
  domain_name,zone_name,delegation_generation,state,zone_revision_id,event_id)
VALUES (:domain,:zone,:generation,:state,:revision,:event)
ON CONFLICT(domain_name) DO UPDATE SET
  zone_name=EXCLUDED.zone_name,
  delegation_generation=EXCLUDED.delegation_generation,
  state=EXCLUDED.state,
  zone_revision_id=EXCLUDED.zone_revision_id,
  event_id=EXCLUDED.event_id,
  updated_at=now()
"""
            ),
            {
                "domain": data["domain_name"],
                "zone": data["zone_name"],
                "generation": generation,
                "state": data["state"],
                "revision": data["zone_revision_id"],
                "event": event["id"],
            },
        )
        comparison = "<=" if data["state"] == "REMOVED" else "<"
        jobs = (
            connection.execute(
                text(
                    f"""
SELECT * FROM cascade_dispatch
WHERE state='PENDING'
  AND context->'delegation_guard'->>'domain_name'=:domain
  AND CAST(context->'delegation_guard'->>'delegation_generation' AS bigint)
      {comparison} :generation
FOR UPDATE
"""
                ),
                {"domain": data["domain_name"], "generation": generation},
            )
            .mappings()
            .all()
        )
        from base_screening.handoff_dispatch import save_command

        for job in jobs:
            save_command(
                connection,
                job["context"],
                job_id=str(job["job_id"]),
                frontier_id=str(job["frontier_id"]),
                stage=str(job["stage"]),
                generation=int(job["generation"]),
                action="CANCEL",
            )
            connection.execute(
                text("UPDATE cascade_dispatch SET state='CANCELLED' WHERE job_id=:job"),
                {"job": job["job_id"]},
            )
