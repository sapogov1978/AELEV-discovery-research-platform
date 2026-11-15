"""Audited owner-only repair of a superseded REQUEST retained in the archive."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, cast

from aelev_contracts.validation import validate_event
from aelev_delivery.journal import compatible_owner_ids, sha, unpack
from sqlalchemy import Engine, text

from base_screening.cascade_events import COMMAND_TOPIC, cascade_event_id
from base_screening.handoff_dispatch import save_command


def _receipt(row: Any) -> dict[str, object]:
    return {
        "command_id": row["command_id"],
        "delivery_id": row["delivery_id"],
        "job_id": row["job_id"],
        "generation": row["generation"],
        "cancel_event_id": row["cancel_event_id"],
        "outcome": "CANCEL_RECORDED",
    }


def reconcile(
    engine: Engine,
    delivery_id: str,
    *,
    actor_id: str,
    idempotency_key: str,
    expected_generation: int,
    expected_payload_digest: str,
    rationale: str,
) -> dict[str, object]:
    if (
        not delivery_id
        or len(delivery_id) > 160
        or not actor_id
        or len(actor_id) > 255
        or not idempotency_key
        or len(idempotency_key) > 200
        or type(expected_generation) is not int
        or expected_generation < 1
        or re.fullmatch(r"sha256:[0-9a-f]{64}", expected_payload_digest) is None
        or not rationale.strip()
        or len(rationale) > 2000
    ):
        raise ValueError("DELIVERY_CANCELLATION_PARAMETERS_INVALID")
    request = {
        "delivery_id": delivery_id,
        "expected_generation": expected_generation,
        "expected_payload_digest": expected_payload_digest,
        "rationale": rationale.strip(),
    }
    encoded = json.dumps(
        request, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    request_digest = sha(encoded.encode())
    identity = json.dumps([actor_id, idempotency_key], separators=(",", ":"))
    command_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            "urn:aelev:base-screening-delivery-cancellation:" + identity,
        )
    )
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL statement_timeout='10s'"))
        connection.execute(text("SET LOCAL lock_timeout='5s'"))
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,78))"),
            {"key": command_id},
        )
        replay = (
            connection.execute(
                text(
                    "SELECT * FROM delivery_cancellation_command "
                    "WHERE actor_id=:actor AND idempotency_key=:key"
                ),
                {"actor": actor_id, "key": idempotency_key},
            )
            .mappings()
            .one_or_none()
        )
        if replay is not None:
            if replay["request_digest"] != request_digest:
                raise ValueError("IDEMPOTENCY_KEY_CONFLICT")
            return _receipt(replay)
        archive = (
            connection.execute(
                text("""
                SELECT a.payload,a.payload_digest,s.topic,s.recipient
                FROM delivery_archive a JOIN delivery_stream s USING(stream_id)
                WHERE a.delivery_id=:id
            """),
                {"id": delivery_id},
            )
            .mappings()
            .one_or_none()
        )
        if archive is None:
            raise KeyError(delivery_id)
        raw = unpack(bytes(archive["payload"]))
        if (
            sha(raw) != archive["payload_digest"]
            or archive["payload_digest"] != expected_payload_digest
        ):
            raise ValueError("DELIVERY_CANCELLATION_DIGEST_MISMATCH")
        if archive["topic"] != COMMAND_TOPIC or archive[
            "recipient"
        ] not in compatible_owner_ids("advance-screening"):
            raise ValueError("DELIVERY_CANCELLATION_RECIPIENT_INVALID")
        event = json.loads(raw)
        validate_event("DiscoveryStageCommand", event)
        data = event["data"]
        if (
            event["source"]
            not in {"urn:aelev:base-screening", "urn:aelev:web-discovery-crawler"}
            or data["stage"] != "SCREENING"
            or data["action"] != "REQUEST"
            or data["generation"] != expected_generation
        ):
            raise ValueError("DELIVERY_CANCELLATION_REQUEST_INVALID")
        # Match normal owner lock order: frontier before its dispatches/outbox.
        connection.execute(
            text(
                "SELECT frontier_id FROM frontier_item WHERE frontier_id=:id FOR UPDATE"
            ),
            {"id": data["frontier_id"]},
        ).scalar_one()
        dispatch = (
            connection.execute(
                text(
                    "SELECT frontier_id,generation,state,context "
                    "FROM cascade_dispatch WHERE job_id=:id FOR UPDATE"
                ),
                {"id": data["job_id"]},
            )
            .mappings()
            .one_or_none()
        )
        if (
            dispatch is None
            or dispatch["state"] != "CANCELLED"
            or any(
                dispatch[k] != data[k] for k in ["frontier_id", "generation", "context"]
            )
        ):
            raise ValueError("DELIVERY_CANCELLATION_DISPATCH_CHANGED")
        source = (
            connection.execute(
                text(
                    "SELECT state,payload,payload_digest FROM outbox_event "
                    "WHERE event_id=:id FOR UPDATE"
                ),
                {"id": event["id"]},
            )
            .mappings()
            .one_or_none()
        )
        if (
            source is None
            or source["state"] != "SUPERSEDED"
            or bytes(source["payload"]) != raw
            or source["payload_digest"] != expected_payload_digest
        ):
            raise ValueError("DELIVERY_CANCELLATION_SOURCE_CHANGED")
        save_command(
            connection,
            cast(dict[str, object], data["context"]),
            job_id=data["job_id"],
            frontier_id=data["frontier_id"],
            stage="SCREENING",
            generation=expected_generation,
            action="CANCEL",
            causation_id=command_id,
        )
        cancel_id = cascade_event_id("base-screening", data["job_id"] + ":CANCEL")
        cancel = (
            connection.execute(
                text(
                    "SELECT payload,payload_digest FROM outbox_event WHERE event_id=:id"
                ),
                {"id": cancel_id},
            )
            .mappings()
            .one()
        )
        cancel_raw = bytes(cancel["payload"])
        cancelled = json.loads(cancel_raw)
        validate_event("DiscoveryStageCommand", cancelled)
        if (
            sha(cancel_raw) != cancel["payload_digest"]
            or cancelled["source"] != "urn:aelev:base-screening"
            or cancelled["data"]["action"] != "CANCEL"
            or any(
                cancelled["data"][key] != data[key]
                for key in ["job_id", "frontier_id", "stage", "generation", "context"]
            )
        ):
            raise ValueError("DELIVERY_CANCELLATION_EVENT_CONFLICT")
        receipt = {
            "command_id": command_id,
            "delivery_id": delivery_id,
            "job_id": data["job_id"],
            "generation": expected_generation,
            "cancel_event_id": cancel_id,
        }
        connection.execute(
            text("""
                INSERT INTO delivery_cancellation_command
                  (command_id,actor_id,idempotency_key,request_digest,request_payload,
                   delivery_id,job_id,generation,cancel_event_id,rationale)
                VALUES (:command_id,:actor,:key,:digest,CAST(:payload AS jsonb),
                        :delivery_id,:job_id,:generation,:cancel_event_id,:rationale)
            """),
            receipt
            | {
                "actor": actor_id,
                "key": idempotency_key,
                "digest": request_digest,
                "payload": encoded,
                "rationale": rationale.strip(),
            },
        )
        return _receipt(receipt)
