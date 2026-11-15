"""Neutral owned site publications and historical cancellation compatibility."""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .events import (
    COMMAND_TOPIC,
    digest,
    encode,
    event,
    object_value,
    structured,
    unwrap,
)
from .model_input import model_request
from .queue import Lease

# Historical-only topics; outgoing() never creates new build requests.
BUILD_TOPIC = "discovery.connector-build-requests.v4"
REVOKE_TOPIC = "discovery.connector-build-request-revocations.v1"
ACCEPTED_TOPIC = "discovery.advance-screening.site-accepted.v1"
REVOKED_TOPIC = "discovery.advance-screening.site-acceptance-revoked.v1"
PUBLICATION_TOPICS = frozenset({ACCEPTED_TOPIC, REVOKED_TOPIC})


def site_identity(url: str) -> tuple[str, str]:
    """Identify the exact public origin, never silently merge other hosts."""
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("ASC_SITE_URL_INVALID")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if any(character.isspace() for character in host) or ":" in host:
        raise ValueError("ASC_SITE_URL_INVALID")
    port = parsed.port
    authority = host
    if port is not None and (parsed.scheme, port) not in {("http", 80), ("https", 443)}:
        authority += ":" + str(port)
    origin = urlunsplit((parsed.scheme, authority, "/", "", ""))
    return digest(origin.encode()), origin


def partition_key(topic: str, raw: bytes, fallback: str) -> str:
    """Neutral publication is ordered by site, legacy streams keep their key."""
    import json

    return (
        str(json.loads(raw)["data"]["site_id"])
        if topic in PUBLICATION_TOPICS
        else fallback
    )


def cancellation(topic: str, raw: bytes) -> tuple[str, bytes]:
    import json

    original = json.loads(raw)
    data = original["data"]
    identity = original["id"] + ":cancel"
    if topic == ACCEPTED_TOPIC:
        return REVOKED_TOPIC, event(
            "AdvanceScreeningSiteAcceptanceRevoked",
            {
                **{
                    key: data[key]
                    for key in ("acceptance_id", "site_id", "policy_ref", "frontier_id")
                },
                "reason": "UPSTREAM_INTENT_CANCELLED",
                **(
                    {"delegation_guard": data["delegation_guard"]}
                    if "delegation_guard" in data
                    else {}
                ),
            },
            identity=identity,
            causation=original["id"],
        )
    if topic == COMMAND_TOPIC:
        return topic, event(
            "DiscoveryStageCommand",
            {
                key: value
                for key, value in {**data, "action": "CANCEL"}.items()
                if key not in {"schema_version", "recorded_at", "provenance"}
            },
            identity=identity,
            causation=original["id"],
        )
    if topic != BUILD_TOPIC:
        raise ValueError("ASC_CANCELLATION_TOPIC_INVALID")
    # Only already recorded historical build requests use this compatibility path.
    return REVOKE_TOPIC, event(
        "ConnectorBuildRequestRevoked",
        {
            "revocation_id": str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
            **{
                key: data[key]
                for key in (
                    "connector_build_request_id",
                    "source_candidate_id",
                    "source_candidate_revision",
                    "policy_decision_id",
                )
            },
            "reason": "UPSTREAM_INTENT_CANCELLED",
        },
        identity=identity,
        causation=original["id"],
    )


def outgoing(
    lease: Lease,
    outcome: str,
    result: dict[str, Any],
    *,
    operator_decision_id: str | None = None,
) -> tuple[str, bytes] | None:
    context = lease.context
    if outcome in {"REJECT", "REVIEW"}:
        return None
    request = model_request(context)
    document = object_value(request["document"])
    body = str(document["text"])
    site_id, site_url = site_identity(context["url"])
    acceptance_id = str(
        uuid.uuid5(uuid.NAMESPACE_URL, "urn:aelev:asc-site-acceptance:" + lease.job_id)
    )
    evidence = {
        "url": context["url"],
        "feature_set_id": context["feature_set_id"],
        "text": body,
        "text_available": True,
        "text_digest": digest(body.encode()),
        "languages": document.get("languages", []),
        "observed_at": context["observed_at"],
        "material_digest": context["material_digest"],
        "policy_ref": context["policy_ref"],
        "policy_definition": unwrap(context["policy_definition"]),
        "classification_stage": result.get("classification_stage", "TFIDF"),
        "classification_request": result.get("request", request),
        "classification_response": result.get(
            "model_response", result["documents"][0]["response"]
        ),
        "model_ref": result["model_ref"],
        "bundle_digest": result["bundle_digest"],
        "technical_research_completed": False,
        "execution_authorized": False,
        "subject_scope": "SITE",
        "acceptance_witness": "PAGE",
        "site_id": site_id,
        "site_url": site_url,
        "operator_decision": (
            result.get("operator_decision") if operator_decision_id else None
        ),
    }
    if result.get("classification_stage") == "OPAQUE_PROVIDER_SITE":
        evidence.update(
            {
                "site_documents": result["documents"],
                "collection": result["collection"],
                "confidence": result.get("confidence"),
                "confidence_kind": result.get("confidence_kind"),
                "routing_policy": result.get("routing_policy"),
                "quality_admitted": result.get("quality_admitted", False),
            }
        )
        if "relevance_score" in result:
            evidence.update(
                relevance_score=result["relevance_score"],
                score_kind=result["score_kind"],
            )
    # Preserve the public compression contract for large Unicode captures.
    import base64
    import gzip

    evidence_value = structured(
        {
            "encoding": "GZIP_BASE64",
            "data_digest": digest(encode(evidence)),
            "payload": base64.b64encode(
                gzip.compress(encode(evidence), mtime=0)
            ).decode(),
        },
        "https://schemas.aelev.dev/discovery-compressed-json/v1",
    )
    data = {
        "acceptance_id": acceptance_id,
        "site_id": site_id,
        "site_url": site_url,
        "source_job_id": lease.job_id,
        "subject_scope": "SITE",
        "frontier_id": lease.frontier_id,
        "policy_ref": context["policy_ref"],
        "policy_decision_id": context["decision_id"],
        "admission_basis": (
            "OPERATOR_ACCEPT" if operator_decision_id else "AUTOMATIC_POLICY"
        ),
        "site_evidence": evidence_value,
    }
    if operator_decision_id:
        data["operator_relevance_decision_id"] = operator_decision_id
    if "delegation_guard" in context:
        data["delegation_guard"] = context["delegation_guard"]
    return ACCEPTED_TOPIC, event(
        "AdvanceScreeningSiteAccepted",
        data,
        identity=acceptance_id,
        causation=lease.job_id,
    )
