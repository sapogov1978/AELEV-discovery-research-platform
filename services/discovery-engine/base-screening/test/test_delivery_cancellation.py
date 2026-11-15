"""Real owner transactions for cancelled REQUESTs retained by durable delivery."""

from __future__ import annotations

import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from aelev_delivery.journal import DeliveryJournal, sha
from postgres_fixture import isolated_database
from sqlalchemy import Connection, text
from test_operator_decisions import (
    _seed_screened_page,  # pyright: ignore[reportPrivateUsage]
)

from base_screening import delivery_cancellation
from base_screening.cascade_events import COMMAND_TOPIC
from base_screening.handoff_dispatch import cancel_dispatches
from base_screening.repository import Repository


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


def _archived_request(database: Connection) -> dict[str, Any]:
    _seed_screened_page(database)
    repository = Repository(database.engine.url.render_as_string(hide_password=False))
    try:
        repository.record_operator_decision(
            "page",
            actor_id="operator",
            idempotency_key="accept",
            action="ACCEPT",
            rationale="saved material",
        )
    finally:
        repository.close()
    row = (
        database.execute(
            text(
                "SELECT event_id,payload,payload_digest FROM outbox_event "
                "WHERE topic=:topic"
            ),
            {"topic": COMMAND_TOPIC},
        )
        .mappings()
        .one()
    )
    raw = bytes(row["payload"])
    event = json.loads(raw)
    DeliveryJournal(database.engine, "base-screening").append_in(
        database, COMMAND_TOPIC, "page", raw
    )
    archived = (
        database.execute(
            text(
                "SELECT delivery_id,payload_digest FROM delivery_archive "
                "WHERE event_id=:id"
            ),
            {"id": row["event_id"]},
        )
        .mappings()
        .one()
    )
    database.commit()
    return dict(archived) | {
        "job_id": event["data"]["job_id"],
        "generation": event["data"]["generation"],
        "event_id": row["event_id"],
        "raw": raw,
    }


def _historical_cancellation(database: Connection) -> dict[str, Any]:
    record = _archived_request(database)
    database.execute(
        text("UPDATE outbox_event SET state='SUPERSEDED' WHERE event_id=:id"),
        {"id": record["event_id"]},
    )
    database.execute(
        text("UPDATE cascade_dispatch SET state='CANCELLED' WHERE job_id=:id"),
        {"id": record["job_id"]},
    )
    database.commit()
    return record


def _repair(
    database: Connection, record: dict[str, Any], **overrides: Any
) -> dict[str, object]:
    parameters: dict[str, Any] = {
        "actor_id": "operator",
        "idempotency_key": "repair",
        "expected_generation": record["generation"],
        "expected_payload_digest": record["payload_digest"],
        "rationale": "Propagate the retained local cancellation.",
    } | overrides
    return delivery_cancellation.reconcile(
        database.engine, record["delivery_id"], **parameters
    )


def _counts(database: Connection) -> dict[str, int]:
    result = {
        name: int(database.execute(text("SELECT count(*) FROM " + name)).scalar_one())
        for name in [
            "delivery_archive",
            "delivery_state",
            "delivery_cancellation_command",
            "outbox_event",
            "frontier_operator_command",
        ]
    }
    database.commit()
    return result


def test_pending_request_cancellation_always_records_a_tombstone(
    database: Connection,
) -> None:
    record = _archived_request(database)
    before = database.execute(text("SELECT * FROM delivery_archive")).mappings().one()
    assert cancel_dispatches(
        database, frontier_id="page", causation_id="policy-rejected"
    ) == (record["job_id"],)
    database.commit()
    rows = (
        database.execute(
            text("SELECT state,payload FROM outbox_event ORDER BY event_id")
        )
        .mappings()
        .all()
    )
    actions = {
        json.loads(bytes(row["payload"]))["data"]["action"]: row["state"]
        for row in rows
    }
    assert actions == {"REQUEST": "SUPERSEDED", "CANCEL": "PENDING"}
    assert (
        database.execute(text("SELECT state FROM cascade_dispatch")).scalar_one()
        == "CANCEL_PENDING"
    )
    assert dict(
        database.execute(text("SELECT * FROM delivery_archive")).mappings().one()
    ) == dict(before)
    assert (
        cancel_dispatches(
            database, frontier_id="page", causation_id="duplicate-rejection"
        )
        == ()
    )
    database.commit()
    assert _counts(database)["outbox_event"] == 2


def test_reconciliation_is_atomic_audited_and_preserves_original_rows(
    database: Connection,
) -> None:
    record = _historical_cancellation(database)
    original = {
        name: dict(database.execute(text("SELECT * FROM " + name)).mappings().one())
        for name in [
            "delivery_archive",
            "delivery_state",
            "cascade_dispatch",
            "frontier_item",
        ]
    }
    controls = [
        dict(r)
        for r in database.execute(
            text("SELECT * FROM process_control ORDER BY role")
        ).mappings()
    ]
    database.commit()
    receipt = _repair(database, record)
    assert receipt["outcome"] == "CANCEL_RECORDED"
    cancel = (
        database.execute(
            text("SELECT payload,payload_digest FROM outbox_event WHERE event_id=:id"),
            {"id": receipt["cancel_event_id"]},
        )
        .mappings()
        .one()
    )
    raw = bytes(cancel["payload"])
    assert sha(raw) == cancel["payload_digest"]
    event = json.loads(raw)
    original_data = json.loads(record["raw"])["data"]
    assert event["data"]["action"] == "CANCEL"
    for key in ["job_id", "frontier_id", "stage", "generation", "context"]:
        assert event["data"][key] == original_data[key]
    assert event["data"]["provenance"]["input_refs"][0]["id"] == receipt["command_id"]
    audit = (
        database.execute(text("SELECT * FROM delivery_cancellation_command"))
        .mappings()
        .one()
    )
    assert (
        audit["actor_id"] == "operator"
        and audit["rationale"] == "Propagate the retained local cancellation."
    )
    assert (
        audit["request_payload"]["expected_payload_digest"] == record["payload_digest"]
    )
    for name, row in original.items():
        assert (
            dict(database.execute(text("SELECT * FROM " + name)).mappings().one())
            == row
        )
    assert controls == [
        dict(r)
        for r in database.execute(
            text("SELECT * FROM process_control ORDER BY role")
        ).mappings()
    ]
    database.commit()
    assert _repair(database, record) == receipt
    assert _counts(database) == {
        "delivery_archive": 1,
        "delivery_state": 1,
        "delivery_cancellation_command": 1,
        "outbox_event": 2,
        "frontier_operator_command": 1,
    }


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"expected_generation": 2}, "REQUEST_INVALID"),
        ({"expected_payload_digest": "sha256:" + "f" * 64}, "DIGEST_MISMATCH"),
        ({"rationale": "   "}, "PARAMETERS_INVALID"),
    ],
)
def test_reconciliation_rejects_wrong_evidence_without_writes(
    database: Connection, changes: dict[str, Any], code: str
) -> None:
    record = _historical_cancellation(database)
    before = _counts(database)
    with pytest.raises(ValueError, match=code):
        _repair(database, record, **changes)
    assert _counts(database) == before


@pytest.mark.parametrize(
    "sql,code",
    [
        ("UPDATE cascade_dispatch SET state='PENDING'", "DISPATCH_CHANGED"),
        ("UPDATE cascade_dispatch SET generation=generation+1", "DISPATCH_CHANGED"),
        ("UPDATE outbox_event SET state='PUBLISHED'", "SOURCE_CHANGED"),
        ("UPDATE delivery_stream SET recipient='deep-screening'", "RECIPIENT_INVALID"),
        (
            "UPDATE delivery_archive SET payload_digest='sha256:'||repeat('f',64)",
            "DIGEST_MISMATCH",
        ),
    ],
)
def test_reconciliation_fails_closed_on_changed_owner_state(
    database: Connection, sql: str, code: str
) -> None:
    record = _historical_cancellation(database)
    database.execute(text(sql))
    database.commit()
    before = _counts(database)
    with pytest.raises(ValueError, match=code):
        _repair(database, record)
    assert _counts(database) == before


def test_reconciliation_key_conflict_cannot_create_another_cancel(
    database: Connection,
) -> None:
    record = _historical_cancellation(database)
    _repair(database, record)
    before = _counts(database)
    with pytest.raises(ValueError, match="IDEMPOTENCY_KEY_CONFLICT"):
        _repair(database, record, rationale="different intent")
    assert _counts(database) == before


def test_concurrent_reconciliation_has_one_cancel_and_one_receipt(
    database: Connection,
) -> None:
    record = _historical_cancellation(database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_repair, database, record) for _ in range(2)]
        receipts = [f.result(timeout=15) for f in futures]
    assert receipts[0] == receipts[1]
    counts = _counts(database)
    assert counts["delivery_cancellation_command"] == 1 and counts["outbox_event"] == 2


def test_failure_after_cancel_creation_rolls_back_cancel_and_audit(
    database: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _historical_cancellation(database)
    before = _counts(database)
    original = delivery_cancellation.save_command

    def failed(*args: Any, **kwargs: Any) -> None:
        original(*args, **kwargs)
        raise RuntimeError("simulated post-write failure")

    monkeypatch.setattr(delivery_cancellation, "save_command", failed)
    with pytest.raises(RuntimeError, match="post-write failure"):
        _repair(database, record)
    assert _counts(database) == before
    monkeypatch.setattr(delivery_cancellation, "save_command", original)
    assert _repair(database, record)["outcome"] == "CANCEL_RECORDED"
