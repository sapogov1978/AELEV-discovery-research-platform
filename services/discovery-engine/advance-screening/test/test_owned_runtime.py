"""Isolated real PostgreSQL tests; never use an application database."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from runtime_fixtures import SoftwarePredictor, context
from runtime_fixtures import command as stage_command
from sqlalchemy import text

from advance_screening.events import COMMAND_TOPIC, digest, encode, event
from advance_screening.handoff import outgoing
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.worker import Worker


def test_paused_role_publishes_local_health_after_committed_presence(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening import health
    from advance_screening.worker import presence

    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "worker")
    monkeypatch.setattr(health, "ROOT", tmp_path)
    presence(
        repository, "worker", "owned-health-fixture", blocker="ASC_MODEL_NOT_CONFIGURED"
    )
    assert health.healthy()
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT desired_state FROM process_control WHERE role='worker'")
            ).scalar_one()
            == "PAUSED"
        )
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM stage_runtime_status "
                    "WHERE worker_id='owned-health-fixture' AND role='worker'"
                )
            ).scalar_one()
            == 1
        )
    health.withdraw("worker", "owned-health-fixture")
    assert not health.healthy()


def assessment_result(model: str = "first") -> dict[str, Any]:
    from advance_screening.model_input import model_request

    return {
        "documents": [{"request": model_request(context()), "response": None}],
        "model_ref": "fixture-model",
        "bundle_digest": digest(model.encode()),
    }


def lifecycle(generation: int, state: str) -> bytes:
    value = json.loads(
        event(
            "DiscoveryStageCommand",
            {
                "job_id": "fixture",
                "frontier_id": "fixture",
                "stage": "SCREENING",
                "action": "REQUEST",
                "generation": 1,
                "context": context(),
            },
            identity=f"lifecycle-{generation}-{state}",
            causation="zone",
        )
    )
    value.update(
        source="urn:aelev:zone-ingestion",
        type="com.aelev.domain-delegation-lifecycle-changed.v1",
        dataschema="https://schemas.aelev.dev/events/v1#/$defs/DomainDelegationLifecycleChanged",
    )
    value["data"] = {
        "schema_version": "1.0.0",
        "recorded_at": value["time"],
        "provenance": {
            "owner_context": "ZONE_INGESTION",
            "producer_id": "zone-ingestion",
            "producer_version": "1",
            "input_refs": [],
        },
        "lifecycle_event_id": value["id"],
        "domain_name": "example.gov",
        "zone_name": "gov",
        "delegation_generation": generation,
        "state": state,
        "operation": "REMOVED" if state == "REMOVED" else "REINTRODUCED",
        "zone_revision_id": "revision",
        "zone_revision_digest": digest(b"zone"),
    }
    return encode(value)


def test_intake_is_independent_idempotent_and_cancel_before_request_is_final(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    raw = stage_command("one", context())
    queue.accept(COMMAND_TOPIC, "one", raw)
    queue.accept(COMMAND_TOPIC, "one", raw)
    assert repository.jobs()["filtered_total"] == 1
    assert repository.details("one")["attempt"] == 0
    assert repository.processing()["processing_requested"] is False
    queue.accept(
        COMMAND_TOPIC, "", stage_command("cancelled", context(), action="CANCEL")
    )
    queue.accept(COMMAND_TOPIC, "", stage_command("cancelled", context()))
    assert repository.details("cancelled")["state"] == "CANCELLED"
    changed = json.loads(raw)
    changed["data"]["context"]["url"] = "https://other.gov/"
    with pytest.raises(ValueError, match="COLLISION"):
        queue.accept(COMMAND_TOPIC, "", encode(changed))
    assert repository.details("one")["context"]["url"] == "https://example.gov/"


def test_expired_attempt_and_cancelled_work_cannot_commit(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context()))
    first = queue.claim("same-worker")
    assert first is not None
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_job SET lease_until=now()-interval '1 second'")
        )
    second = queue.claim("same-worker")
    assert second is not None and second.attempt == first.attempt + 1
    assert not queue.complete(first, "REJECT", {"verdict": "old"}, None)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context(), action="CANCEL"))
    assert not queue.complete(second, "REJECT", {"verdict": "late"}, None)
    assert repository.jobs()["activity"]["processed_jobs"] == 0  # type: ignore[index]


def test_model_failure_history_survives_restart_and_terminal_retry_limit(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("model-failure", context()))
    trail = [{"attempt": 1, "code": "ASC_COMPUTE_TIMEOUT", "retry_after_seconds": 0}]
    for index in range(3):
        lease = queue.claim("model-worker", "model-digest")
        assert lease is not None
        queue.fail(lease, "ASC_COMPUTE_TIMEOUT", model_attempts=trail)
        # A fresh adapter observes the same durable history, not in-memory state.
        queue = Queue(repository.engine)
        with repository.engine.begin() as connection:
            row = connection.execute(
                text(
                    "SELECT state,failure_count,error_code,available_at>now() "
                    "FROM stage_job WHERE job_id='model-failure'"
                )
            ).one()
            assert row == (
                "FAILED" if index == 2 else "RETRY",
                index + 1,
                "ASC_COMPUTE_TIMEOUT",
                True,
            )
            connection.execute(
                text(
                    "UPDATE stage_job SET available_at=now() "
                    "WHERE job_id='model-failure'"
                )
            )
    assert queue.claim("model-worker", "model-digest") is None
    with repository.engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT result FROM stage_assessment "
                    "WHERE job_id='model-failure' ORDER BY attempt"
                )
            )
            .scalars()
            .all()
        )
        assert (
            rows
            == [{"error_code": "ASC_COMPUTE_TIMEOUT", "runtime_attempts": trail}] * 3
        )
        assert (
            connection.execute(text("SELECT count(*) FROM stage_outbox")).scalar_one()
            == 0
        )


def test_removal_wins_within_generation_and_unknown_new_generation_waits(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("future", context(generation=2)))
    assert queue.claim("worker") is None
    active = lifecycle(2, "ACTIVE")
    queue.lifecycle(active)
    lease = queue.claim("worker")
    assert lease is not None
    queue.lifecycle(lifecycle(2, "REMOVED"))
    queue.lifecycle(active)
    assert repository.details("future")["state"] == "CANCELLED"
    assert not queue.complete(lease, "REJECT", {}, None)
    queue.accept(COMMAND_TOPIC, "", stage_command("new", context(generation=3)))
    assert queue.claim("worker") is None
    queue.lifecycle(lifecycle(3, "ACTIVE"))
    assert queue.claim("worker") is not None


def test_result_and_downstream_intent_are_atomic_and_cancel_is_propagated(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context()))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    intent = outgoing(lease, "ACCEPT", result)
    assert queue.complete(lease, "ACCEPT", result, intent)
    assert not queue.complete(lease, "ACCEPT", result, intent)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context(), action="CANCEL"))
    with repository.engine.connect() as connection:
        rows = (
            connection.execute(
                text("SELECT payload FROM stage_outbox ORDER BY created_at,event_id")
            )
            .scalars()
            .all()
        )
    assert [json.loads(bytes(raw))["type"] for raw in rows] == [
        "com.aelev.advance-screening-site-accepted.v1",
        "com.aelev.advance-screening-site-acceptance-revoked.v1",
    ]
    assert repository.details("one")["result"] == result
    assert repository.jobs()["activity"]["processed_jobs"] == 1  # type: ignore[index]


@pytest.mark.parametrize("outcome", ["ACCEPT", "REVIEW"])
def test_published_handoffs_count_jobs_not_decisions_retries_or_cancellations(
    repository: Repository, outcome: str
) -> None:
    queue = Queue(repository.engine)
    material = context()
    queue.accept(COMMAND_TOPIC, "", stage_command("one", material))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    # The legacy RESEARCH route remains countable without creating new REVIEW handoffs.
    intent = outgoing(lease, "ACCEPT", result)
    if outcome == "REVIEW":
        intent = (
            COMMAND_TOPIC,
            event(
                "DiscoveryStageCommand",
                {
                    "job_id": "legacy-next",
                    "frontier_id": lease.frontier_id,
                    "stage": "RESEARCH",
                    "action": "REQUEST",
                    "generation": 1,
                    "context": material,
                },
                identity="legacy",
                causation=lease.job_id,
            ),
        )
    assert queue.complete(lease, "ACCEPT", result, intent)
    assert repository.jobs()["handoffs"] == {"published_jobs": 0}
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_outbox SET published_at=now()"))
        connection.execute(
            text("""
            INSERT INTO stage_outbox(event_id,topic,partition_key,payload,job_id,
                                     published_at)
            SELECT event_id||'-duplicate',topic,partition_key,payload,job_id,now()
            FROM stage_outbox
        """)
        )
    assert repository.jobs()["handoffs"] == {"published_jobs": 1}
    assert repository.jobs(selection="rejected", search="absent")["handoffs"] == {
        "published_jobs": 1
    }
    queue.accept(COMMAND_TOPIC, "", stage_command("one", material, action="CANCEL"))
    with repository.engine.begin() as connection:
        connection.execute(text("UPDATE stage_outbox SET published_at=now()"))
    assert repository.jobs()["handoffs"] == {"published_jobs": 1}


def test_worker_keeps_process_control_independent_of_software_predictor(
    repository: Repository, tmp_path: Path
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context()))
    raw = b"software-workflow-only"
    path = tmp_path / "release.json"
    path.write_bytes(raw)
    worker = Worker(repository, path, digest(raw), loader=SoftwarePredictor)
    assert worker.once() is False
    assert repository.details("one")["attempt"] == 0
    control = repository.processes.overview()["processes"]
    revision = next(row["revision"] for row in control if row["role"] == "worker")  # type: ignore[union-attr]
    repository.processes.command(
        "worker",
        action="RESUME",
        actor_id="operator",
        idempotency_key="resume",
        expected_revision=revision,
        rationale="Software fixture",
    )
    assert worker.once()
    assert repository.details("one")["outcome"] == "ACCEPT"
    assert repository.processing()["processing_enabled"] is True


def test_missing_model_does_not_claim_or_count_jobs(
    repository: Repository, tmp_path: Path
) -> None:
    Queue(repository.engine).accept(COMMAND_TOPIC, "", stage_command("one", context()))
    worker = Worker(repository, tmp_path / "absent", "UNCONFIGURED")
    assert worker.once() is False
    assert repository.details("one")["attempt"] == 0
    assert repository.processing()["activation_blocker"] == "ASC_COMPUTE_NOT_CONFIGURED"


def test_pause_drains_current_unit_and_prevents_the_next_unit(
    repository: Repository,
) -> None:
    repository.processes.command(
        "worker",
        action="RESUME",
        actor_id="operator",
        idempotency_key="start",
        expected_revision=2,
        rationale="Test",
    )
    entered, finish = threading.Event(), threading.Event()

    def unit() -> None:
        with repository.processes.work("worker") as allowed:
            assert allowed
            entered.set()
            assert finish.wait(5)

    thread = threading.Thread(target=unit)
    thread.start()
    assert entered.wait(5)
    try:
        repository.processes.command(
            "worker",
            action="PAUSE",
            actor_id="operator",
            idempotency_key="stop",
            expected_revision=3,
            rationale="Test",
        )
        rows = cast(list[dict[str, Any]], repository.processes.overview()["processes"])
        assert (
            next(row for row in rows if row["role"] == "worker")["effective_state"]
            == "DRAINING"
        )
    finally:
        finish.set()
        thread.join(5)
    operation = Mock()
    repository.processes.run("worker", operation)
    operation.assert_not_called()


def test_outbox_retains_exact_bytes_without_recipient_debt_on_broker_retry(
    repository: Repository,
) -> None:
    from aelev_delivery.journal import DeliveryJournal

    from advance_screening.delivery import resolve_recipients
    from advance_screening.transport import Outbox

    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", stage_command("one", context()))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    queue.complete(lease, "ACCEPT", result, outgoing(lease, "ACCEPT", result))
    assert repository.jobs()["handoffs"] == {"published_jobs": 0}
    publisher = Outbox.__new__(Outbox)
    publisher.journal = DeliveryJournal(
        repository.engine, repository.owner, resolve_recipients=resolve_recipients
    )
    publisher.producer = Mock()
    error: object = "broker unavailable"

    def sent(_topic: str, **kwargs: Any) -> None:
        with repository.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM stage_outbox WHERE payload IS NOT NULL")
                ).scalar_one()
                == 1
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM delivery_archive")
                ).scalar_one()
                == 0
            )
        kwargs["on_delivery"](error, None)

    publisher.producer.produce.side_effect = sent
    assert publisher.once() == 0
    assert repository.jobs()["handoffs"] == {"published_jobs": 0}
    first = publisher.producer.produce.call_args.kwargs["value"]
    error = None
    assert publisher.once() == 1
    assert repository.jobs()["handoffs"] == {"published_jobs": 1}
    assert publisher.producer.produce.call_args.kwargs["value"] == first
    assert publisher.once() == 0
    assert repository.jobs()["handoffs"] == {"published_jobs": 1}


def test_cancel_suppresses_new_native_admission_and_publishes_one_tombstone(
    repository: Repository,
) -> None:
    from aelev_delivery.journal import DeliveryJournal

    from advance_screening.delivery import resolve_recipients
    from advance_screening.transport import Outbox

    queue = Queue(repository.engine)
    material = context()
    queue.accept(COMMAND_TOPIC, "", stage_command("one", material))
    lease = queue.claim("worker")
    assert lease is not None
    result = assessment_result()
    queue.complete(lease, "ACCEPT", result, outgoing(lease, "ACCEPT", result))
    queue.accept(COMMAND_TOPIC, "", stage_command("one", material, action="CANCEL"))
    publisher = Outbox.__new__(Outbox)
    publisher.journal = DeliveryJournal(
        repository.engine, repository.owner, resolve_recipients=resolve_recipients
    )
    publisher.producer = Mock()

    def sent(_topic: str, **kwargs: Any) -> None:
        kwargs["on_delivery"](None, None)

    publisher.producer.produce.side_effect = sent
    assert publisher.once() == 1
    assert (
        json.loads(publisher.producer.produce.call_args.kwargs["value"])["type"]
        == "com.aelev.advance-screening-site-acceptance-revoked.v1"
    )
    assert publisher.once() == 0
    assert repository.jobs()["handoffs"] == {"published_jobs": 0}


def test_service_api_commands_require_auth_revision_and_idempotency(
    repository: Repository,
) -> None:
    from fastapi.testclient import TestClient

    from advance_screening.api import create_app
    from advance_screening.auth import OperatorIdentity

    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    browser = TestClient(
        create_app(
            repository,
            auth,
            issuer="https://identity.invalid",
            client_id="advance-screening-swagger",
        )
    )
    body = {"action": "RESUME", "expected_revision": 2, "rationale": "Disposable test"}
    headers = {"Authorization": "Bearer fixture", "Idempotency-Key": "operator-start"}
    endpoint = "/processes/worker/commands"
    assert browser.post(endpoint, json=body).status_code == 401
    accepted = browser.post(endpoint, json=body, headers=headers)
    assert accepted.status_code == 202
    assert browser.post(endpoint, json=body, headers=headers).json() == accepted.json()
    assert (
        browser.post(
            endpoint, json=body, headers={**headers, "Idempotency-Key": "stale-view"}
        ).status_code
        == 409
    )
    actual = browser.get("/overview", headers=headers).json()
    assert actual["processing_requested"] is True
    assert actual["processing_enabled"] is False
