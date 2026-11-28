"""Explicit, immutable thematic context for bounded native USER research."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Connection, text

from .contracts import SHA256, digest, encode
from .policy_projection import PolicyContextError, validate_subject_snapshot

USER_SOURCES = ("USER_DOMAIN_LIST", "USER_RESEARCH_TARGET")
BINDING_FIELDS = (
    "job_id",
    "acceptance_id",
    "target_id",
    "target_url",
    "source_scope_ref",
    "policy_ref",
    "publication_id",
    "snapshot_digest",
)


def _identity(value: Mapping[str, Any]) -> dict[str, object]:
    return {field: cast(object, value[field]) for field in BINDING_FIELDS}


def read_user_policy_binding(
    connection: Connection, job_id: str
) -> dict[str, object] | None:
    """Read historical context without requiring an active current Scope."""
    row = (
        connection.execute(
            text(
                "SELECT b.*,j.acceptance_id current_acceptance_id,"
                "j.target_id current_target_id,a.target_url current_target_url,"
                "a.policy_ref current_scope_ref,a.admission_source,"
                "a.override_previous_stages,p.snapshot "
                "FROM deep_user_policy_binding b "
                "JOIN deep_job j ON j.job_id=b.job_id "
                "JOIN deep_acceptance a ON a.acceptance_id=j.acceptance_id "
                "JOIN deep_policy_context p ON p.policy_ref=b.policy_ref "
                "WHERE b.job_id=:job"
            ),
            {"job": job_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    if (
        row["acceptance_id"] != row["current_acceptance_id"]
        or row["target_id"] != row["current_target_id"]
        or row["target_url"] != row["current_target_url"]
        or row["source_scope_ref"] != row["current_scope_ref"]
        or row["admission_source"] not in USER_SOURCES
        or not row["override_previous_stages"]
    ):
        raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
    snapshot = validate_subject_snapshot(row["snapshot"])
    if any(
        row[field] != snapshot[field]
        for field in ("policy_ref", "publication_id", "snapshot_digest")
    ):
        raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
    result = _identity(cast(Mapping[str, Any], row))
    if row["binding_digest"] != digest(encode(result)):
        raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
    return {
        **result,
        "binding_digest": row["binding_digest"],
        "created_by_request_id": str(row["created_by_request_id"]),
    }


def bind_user_target(
    connection: Connection,
    *,
    job_id: str,
    target_url: str,
    policy_ref: str,
    request_id: str,
    actor: str,
    rationale: str,
) -> dict[str, object]:
    """Bind a USER job and its exact audited step inside the caller transaction."""
    if (
        not 1 <= len(job_id) <= 160
        or not target_url.strip()
        or not SHA256.fullmatch(policy_ref)
        or not 1 <= len(actor.strip()) <= 240
        or not 1 <= len(rationale.strip()) <= 1000
    ):
        raise ValueError("DSS_USER_POLICY_BINDING_REQUEST_INVALID")
    request_id = str(UUID(request_id))
    expected_request = {
        "job_id": job_id,
        "actor": actor,
        "rationale": rationale,
        "review_before_publish": True,
        "user_target": {"target_url": target_url, "policy_ref": policy_ref},
    }
    step = (
        connection.execute(
            text(
                "SELECT job_id,actor,rationale,request_digest,state "
                "FROM deep_single_step WHERE request_id=:request"
            ),
            {"request": request_id},
        )
        .mappings()
        .one_or_none()
    )
    if step is None or any(
        step[field] != value
        for field, value in {
            "job_id": job_id,
            "actor": actor,
            "rationale": rationale,
            "request_digest": digest(encode(expected_request)),
            "state": "RUNNING",
        }.items()
    ):
        raise ValueError("DSS_USER_POLICY_STEP_NOT_AUTHORIZED")
    # Scope event handlers may take acceptance/job locks before updating Scope.
    # Do not take a Scope row lock here and introduce the inverse lock order.
    acceptance = (
        connection.execute(
            text(
                "SELECT a.acceptance_id,a.target_id,a.target_url,a.policy_ref,"
                "a.admission_source,a.override_previous_stages,a.active "
                "FROM deep_acceptance a JOIN deep_job j USING(acceptance_id) "
                "WHERE j.job_id=:job FOR UPDATE OF a"
            ),
            {"job": job_id},
        )
        .mappings()
        .one_or_none()
    )
    job = (
        connection.execute(
            text("SELECT state FROM deep_job WHERE job_id=:job FOR UPDATE"),
            {"job": job_id},
        )
        .mappings()
        .one_or_none()
    )
    scope = (
        connection.execute(
            text(
                "SELECT mode,list_digest FROM deep_scope_state "
                "WHERE scope_id='discovery'"
            )
        )
        .mappings()
        .one()
    )
    blocked = connection.execute(
        text(
            "SELECT EXISTS(SELECT 1 FROM deep_operator_guidance WHERE job_id=:job) "
            "OR EXISTS(SELECT 1 FROM deep_compute_submission WHERE job_id=:job "
            "AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
        ),
        {"job": job_id},
    ).scalar_one()
    if (
        acceptance is None
        or job is None
        or job["state"] not in {"PENDING", "ENRICHMENT_PENDING", "RETRY"}
        or not acceptance["active"]
        or acceptance["admission_source"] not in USER_SOURCES
        or not acceptance["override_previous_stages"]
        or acceptance["target_url"] != target_url
        or scope["mode"] not in {"USER_LIST", "INTERNET_AND_USER_LIST"}
        or scope["list_digest"] != acceptance["policy_ref"]
        or blocked
    ):
        raise ValueError("DSS_SINGLE_STEP_USER_TARGET_NOT_ELIGIBLE")
    snapshot_row = connection.execute(
        text("SELECT snapshot FROM deep_policy_context WHERE policy_ref=:policy"),
        {"policy": policy_ref},
    ).scalar_one_or_none()
    conflict = connection.execute(
        text(
            "SELECT EXISTS(SELECT 1 FROM deep_policy_context_conflict "
            "WHERE policy_ref=:policy)"
        ),
        {"policy": policy_ref},
    ).scalar_one()
    if conflict:
        raise PolicyContextError("DSS_POLICY_CONTEXT_CONFLICT")
    if snapshot_row is None:
        raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
    snapshot = validate_subject_snapshot(snapshot_row)
    binding: dict[str, object] = {
        "job_id": job_id,
        "acceptance_id": acceptance["acceptance_id"],
        "target_id": acceptance["target_id"],
        "target_url": target_url,
        "source_scope_ref": acceptance["policy_ref"],
        "policy_ref": policy_ref,
        "publication_id": snapshot["publication_id"],
        "snapshot_digest": snapshot["snapshot_digest"],
    }
    binding_digest = digest(encode(binding))
    connection.execute(
        text(
            "INSERT INTO deep_user_policy_binding("
            "job_id,acceptance_id,target_id,target_url,source_scope_ref,policy_ref,"
            "publication_id,snapshot_digest,binding_digest,created_by_request_id,"
            "actor_id,rationale) VALUES(:job_id,:acceptance_id,:target_id,:target_url,"
            ":source_scope_ref,:policy_ref,:publication_id,:snapshot_digest,"
            ":binding_digest,:request,:actor,:rationale) "
            "ON CONFLICT(job_id) DO NOTHING"
        ),
        {
            **binding,
            "binding_digest": binding_digest,
            "request": request_id,
            "actor": actor,
            "rationale": rationale,
        },
    )
    stored = read_user_policy_binding(connection, job_id)
    if stored is None or stored["binding_digest"] != binding_digest:
        raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
    connection.execute(
        text(
            "INSERT INTO deep_user_policy_step(request_id,job_id,binding_digest,"
            "request_digest) VALUES(:request,:job,:binding,:request_digest) "
            "ON CONFLICT(request_id) DO NOTHING"
        ),
        {
            "request": request_id,
            "job": job_id,
            "binding": binding_digest,
            "request_digest": step["request_digest"],
        },
    )
    authorized = connection.execute(
        text(
            "SELECT EXISTS(SELECT 1 FROM deep_user_policy_step WHERE "
            "request_id=:request AND job_id=:job AND binding_digest=:binding "
            "AND request_digest=:request_digest)"
        ),
        {
            "request": request_id,
            "job": job_id,
            "binding": binding_digest,
            "request_digest": step["request_digest"],
        },
    ).scalar_one()
    if not authorized:
        raise ValueError("DSS_USER_POLICY_STEP_NOT_AUTHORIZED")
    return stored
