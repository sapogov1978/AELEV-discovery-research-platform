"""Durably hand non-rejected pages to advance-screening through Kafka outbox."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, cast

from sqlalchemy import Connection, text

from base_screening.cascade_events import (
    COMMAND_TOPIC,
    cascade_event_id,
    compressed_structured,
    event_bytes,
    structured,
)


def save_command(
    connection: Connection,
    context: dict[str, object],
    *,
    job_id: str,
    frontier_id: str,
    stage: str,
    generation: int,
    action: str,
    causation_id: str | None = None,
) -> None:
    causation = causation_id or str(context["decision_id"])
    raw = event_bytes(
        "DiscoveryStageCommand",
        {
            "job_id": job_id,
            "frontier_id": frontier_id,
            "stage": stage,
            "generation": generation,
            "action": action,
            "context": context,
        },
        producer="base-screening",
        identity=f"{job_id}:{action}",
        causation=causation,
    )
    event = cast(dict[str, object], json.loads(raw))
    connection.execute(
        text("""
            INSERT INTO outbox_event(
                event_id,event_type,topic,partition_key,payload_digest,payload
            ) VALUES (
                :id,'com.aelev.discovery-stage-command.v1',:topic,:key,:digest,:raw
            ) ON CONFLICT DO NOTHING
        """),
        {
            "id": event["id"],
            "topic": COMMAND_TOPIC,
            "key": frontier_id,
            "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "raw": raw,
        },
    )


def _dispatch_material(
    connection: Connection,
    decision_id: str,
    *,
    allow_skip: bool,
    required: bool,
) -> tuple[dict[str, Any], dict[str, object]] | None:
    row = (
        connection.execute(
            text("""
                SELECT decision.state, decision.reason_codes,
                       decision.semantic_evidence,
                       decision.feature_set_id, features.features,
                       features.frontier_id, features.resolved_url,
                       features.observed_at, features.content_digest,
                       item.url AS original_url, item.depth, item.domain_name,
                       policy.definition, policy.pms_policy_ref,
                       policy.state AS policy_status
                FROM frontier_policy_decision AS decision
                JOIN frontier_feature_set AS features USING(feature_set_id)
                JOIN frontier_item AS item USING(frontier_id)
                JOIN exploration_policy AS policy
                  ON policy.policy_id=decision.policy_id
                 AND policy.version=decision.version
                WHERE decision.decision_id=:decision
            """),
            {"decision": decision_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        if required:
            raise ValueError("OPERATOR_DECISION_EVIDENCE_REQUIRED")
        return None
    if row["policy_status"] != "ACTIVE" or (row["state"] == "SKIP" and not allow_skip):
        if required:
            raise ValueError("OPERATOR_DECISION_CURRENT_POLICY_REQUIRED")
        return None
    if not row["pms_policy_ref"]:
        if required:
            raise ValueError("OPERATOR_DECISION_POLICY_REFERENCE_REQUIRED")
        raise RuntimeError("PMS_POLICY_PROJECTION_REQUIRED")
    evidence = cast(dict[str, Any], row["semantic_evidence"] or {})
    features = dict(row["features"])
    localization_required = row["definition"].get("subject_profile") is not None
    allowed_localization_states = (
        ("READY",) if localization_required else ("READY", "NOT_REQUIRED")
    )
    localization_state = features.get(
        "localization_status", "PENDING" if localization_required else "NOT_REQUIRED"
    )
    if (
        localization_state not in allowed_localization_states
        or "POLICY_LOCALIZATION_PENDING" in row["reason_codes"]
    ):
        cancel_dispatches(
            connection,
            frontier_id=str(row["frontier_id"]),
            causation_id=decision_id,
        )
        return None
    if isinstance(evidence.get("request"), dict):
        features["handoff_request"] = evidence["request"]
    if not isinstance(features.get("handoff_request"), dict):
        if required:
            raise ValueError("OPERATOR_DECISION_EVIDENCE_REQUIRED")
        return None

    origin = (
        connection.execute(
            text("""
                SELECT EXISTS(
                    SELECT 1 FROM frontier_provenance
                    WHERE frontier_id=:frontier
                      AND origin_kind='ZONE_INGESTION_DOMAIN'
                ) AS zone_input_ever,
                EXISTS(
                    SELECT 1 FROM frontier_provenance
                    WHERE frontier_id=:frontier
                      AND origin_kind='ZONE_INGESTION_DOMAIN' AND active
                ) AS zone_input_active
            """),
            {"frontier": row["frontier_id"]},
        )
        .mappings()
        .one()
    )
    delegation = (
        connection.execute(
            text(
                "SELECT zone_name,generation,last_revision_id,active "
                "FROM domain_delegation WHERE domain_name=:domain FOR KEY SHARE"
            ),
            {"domain": row["domain_name"]},
        )
        .mappings()
        .one_or_none()
    )
    if origin["zone_input_ever"] and (
        delegation is None
        or not delegation["active"]
        or not origin["zone_input_active"]
    ):
        if required:
            raise ValueError("OPERATOR_DECISION_ACTIVE_PROVENANCE_REQUIRED")
        return None

    target_url = str(evidence.get("document_url") or row["resolved_url"])
    context: dict[str, object] = {
        "decision_id": decision_id,
        "feature_set_id": row["feature_set_id"],
        "material_digest": row["content_digest"],
        "policy_ref": row["pms_policy_ref"],
        "policy_definition": structured(
            row["definition"],
            "https://schemas.aelev.dev/crawler-exploration-policy/v1",
        ),
        "original_url": row["original_url"],
        "url": target_url,
        "depth": row["depth"],
        "features": compressed_structured(features),
        "observed_at": row["observed_at"].isoformat(),
    }
    if delegation is not None and delegation["active"]:
        context["delegation_guard"] = {
            "domain_name": row["domain_name"],
            "zone_name": delegation["zone_name"],
            "delegation_generation": int(delegation["generation"]),
            "zone_revision_id": delegation["last_revision_id"],
        }
    return dict(row), context


def dispatch_decision(connection: Connection, decision_id: str) -> None:
    material = _dispatch_material(
        connection,
        decision_id,
        allow_skip=False,
        required=False,
    )
    if material is None:
        return
    row, context = material
    existing = connection.execute(
        text("""
            SELECT job_id FROM cascade_dispatch
            WHERE frontier_id = :frontier_id
              AND state NOT IN ('CANCEL_PENDING','CANCELLED')
            ORDER BY generation DESC, created_at DESC, job_id DESC
            LIMIT 1
            FOR UPDATE
        """),
        {"frontier_id": row["frontier_id"]},
    ).scalar_one_or_none()
    if existing is not None:
        return
    generation = int(
        connection.execute(
            text(
                "SELECT COALESCE(max(generation), 0) + 1 "
                "FROM cascade_dispatch WHERE frontier_id = :frontier_id"
            ),
            {"frontier_id": row["frontier_id"]},
        ).scalar_one()
    )
    target_url = str(context["url"])
    job_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"urn:aelev:base-screening-handoff:{decision_id}:{target_url}",
        )
    )
    inserted = connection.execute(
        text("""
            INSERT INTO cascade_dispatch(
                job_id,frontier_id,decision_id,stage,generation,context,protocol
            ) VALUES (
                :job,:frontier,:decision,'SCREENING',:generation,
                CAST(:context AS jsonb),
                'BASE_SCREENING_V1'
            ) ON CONFLICT DO NOTHING RETURNING job_id
        """),
        {
            "job": job_id,
            "frontier": row["frontier_id"],
            "decision": decision_id,
            "generation": generation,
            "context": json.dumps(context),
        },
    ).scalar_one_or_none()
    if inserted is None:
        return
    save_command(
        connection,
        context,
        job_id=job_id,
        frontier_id=str(row["frontier_id"]),
        stage="SCREENING",
        generation=generation,
        action="REQUEST",
    )


def dispatch_operator_accept(
    connection: Connection,
    *,
    decision_id: str,
    command_id: str,
    required: bool = True,
) -> str | None:
    """Create a new handoff generation after an explicit operator acceptance."""
    try:
        material = _dispatch_material(
            connection,
            decision_id,
            allow_skip=True,
            required=required,
        )
    except RuntimeError as error:
        if required or str(error) != "PMS_POLICY_PROJECTION_REQUIRED":
            raise
        return None
    if material is None:
        return None
    row, context = material
    existing = connection.execute(
        text("""
                SELECT job_id FROM cascade_dispatch
                WHERE frontier_id = :frontier_id
                  AND state NOT IN ('CANCEL_PENDING','CANCELLED')
                ORDER BY generation DESC, created_at DESC, job_id DESC
                LIMIT 1
            """),
        {"frontier_id": row["frontier_id"]},
    ).scalar_one_or_none()
    if existing is not None:
        return str(existing)
    generation = int(
        connection.execute(
            text(
                "SELECT COALESCE(max(generation), 0) + 1 "
                "FROM cascade_dispatch WHERE frontier_id = :frontier_id"
            ),
            {"frontier_id": row["frontier_id"]},
        ).scalar_one()
    )
    target_url = str(context["url"])
    job_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"urn:aelev:base-screening-operator-handoff:{command_id}:{target_url}",
        )
    )
    connection.execute(
        text("""
            INSERT INTO cascade_dispatch(
                job_id,frontier_id,decision_id,stage,generation,context,protocol
            ) VALUES (
                :job,:frontier,:decision,'SCREENING',:generation,
                CAST(:context AS jsonb),'BASE_SCREENING_V1'
            )
        """),
        {
            "job": job_id,
            "frontier": row["frontier_id"],
            "decision": decision_id,
            "generation": generation,
            "context": json.dumps(context),
        },
    )
    save_command(
        connection,
        context,
        job_id=job_id,
        frontier_id=str(row["frontier_id"]),
        stage="SCREENING",
        generation=generation,
        action="REQUEST",
        causation_id=command_id,
    )
    return job_id


def cancel_dispatches(
    connection: Connection,
    *,
    frontier_id: str,
    causation_id: str,
) -> tuple[str, ...]:
    """Cancel or suppress every current handoff for a rejected frontier item."""
    rows = tuple(
        connection.execute(
            text("""
                SELECT job_id, generation, context
                FROM cascade_dispatch
                WHERE frontier_id = :frontier_id
                  AND state NOT IN ('CANCEL_PENDING','CANCELLED')
                ORDER BY generation, created_at, job_id
                FOR UPDATE
            """),
            {"frontier_id": frontier_id},
        ).mappings()
    )
    cancelled: list[str] = []
    for row in rows:
        job_id = str(row["job_id"])
        request_event_id = cascade_event_id("base-screening", f"{job_id}:REQUEST")
        request_state = connection.execute(
            text("SELECT state FROM outbox_event WHERE event_id = :event_id"),
            {"event_id": request_event_id},
        ).scalar_one_or_none()
        if request_state == "PENDING":
            connection.execute(
                text(
                    "UPDATE outbox_event SET state='SUPERSEDED' "
                    "WHERE event_id=:event_id AND state='PENDING'"
                ),
                {"event_id": request_event_id},
            )
        # The immutable delivery archive or an in-flight publisher may already
        # hold this REQUEST. Suppression in the ordinary outbox cannot revoke it.
        save_command(
            connection,
            cast(dict[str, object], row["context"]),
            job_id=job_id,
            frontier_id=frontier_id,
            stage="SCREENING",
            generation=int(row["generation"]),
            action="CANCEL",
            causation_id=causation_id,
        )
        connection.execute(
            text("UPDATE cascade_dispatch SET state=:state WHERE job_id=:job_id"),
            {"state": "CANCEL_PENDING", "job_id": job_id},
        )
        cancelled.append(job_id)
    return tuple(cancelled)


def cancel_operator_dispatches(
    connection: Connection,
    *,
    frontier_id: str,
    command_id: str,
) -> tuple[str, ...]:
    """Cancel current handoffs using an operator command as causation."""
    return cancel_dispatches(
        connection,
        frontier_id=frontier_id,
        causation_id=command_id,
    )
