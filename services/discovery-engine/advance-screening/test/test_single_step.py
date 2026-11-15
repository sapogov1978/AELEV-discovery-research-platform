"""One audited site, retained pause, durable fencing and explicit retries."""

from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from runtime_fixtures import command, context
from sqlalchemy import text

from advance_screening import single_step
from advance_screening.events import COMMAND_TOPIC
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.worker import Worker


class Model:
    model_ref = "software-fixture-not-a-model-admission"
    bundle_digest = "sha256:" + "a" * 64
    info: dict[str, Any] = {}
    policy_refs = (context()["policy_ref"],)

    def __init__(self, *_: Any) -> None:
        self.classifier = self

    def ready(self) -> None:
        pass

    def classify(self, material: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "REVIEW", {
            "bundle_digest": self.bundle_digest,
            "model_response": {"matches_policy": True},
        }


def test_one_step_never_enables_or_drains_the_queue(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = Queue(repository.engine)
    for name in ("first", "second"):
        queue.accept(COMMAND_TOPIC, "", command(name, context()))
    monkeypatch.setattr(single_step, "OpaqueComputeProvider", Model)
    worker = Worker(repository, Path("software-fixture"), Model.bundle_digest)
    request = str(uuid4())
    result = single_step.step(repository, request, worker)
    assert result["state"] == "COMPLETED"
    assert result["job_id"] == "first"
    assert repository.details("first")["state"] == "OPERATOR_REVIEW"
    assert repository.details("second")["attempt"] == 0
    assert not repository.processing()["processing_requested"]
    single_step.step(repository, request, worker)
    assert repository.details("second")["attempt"] == 0
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_assessment")
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_single_step")
            ).scalar_one()
            == 1
        )


def test_running_step_blocks_resume_at_the_database_boundary(
    repository: Repository,
) -> None:
    with repository.engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO stage_single_step(
                request_id,actor,state,model_digest,lease_until)
            VALUES(:id,'fixture','RUNNING','fixture',now()+interval '120 seconds')
        """),
            {"id": str(uuid4())},
        )
    processes = cast(list[dict[str, Any]], repository.processes.overview()["processes"])
    revision = next(row["revision"] for row in processes if row["role"] == "worker")  # type: ignore[union-attr]
    with pytest.raises(Exception, match="ASC_SINGLE_STEP_ACTIVE"):
        repository.processes.command(
            "worker",
            action="RESUME",
            actor_id="fixture",
            expected_revision=revision,
            idempotency_key="fixture",
            rationale="Software race test",
        )
    assert not repository.processing()["processing_requested"]


def test_targeted_step_never_substitutes_another_job(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = Queue(repository.engine)
    for name in ("first", "second"):
        queue.accept(COMMAND_TOPIC, "", command(name, context()))
    monkeypatch.setattr(single_step, "OpaqueComputeProvider", Model)
    worker = Worker(repository, Path("software-fixture"), Model.bundle_digest)
    result = single_step.step(repository, str(uuid4()), worker, target_job_id="second")
    assert result["job_id"] == "second"
    assert repository.details("first")["attempt"] == 0
    result = single_step.step(repository, str(uuid4()), worker, target_job_id="missing")
    assert result["state"] == "EMPTY"
    assert repository.details("first")["attempt"] == 0
    assert not repository.processing()["processing_requested"]


def test_renewal_never_revives_a_lost_attempt(repository: Repository) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("lease", context()))
    lease = queue.claim("first")
    assert lease is not None and queue.renew(lease)
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_job SET lease_until=now()-interval '1 second'")
        )
    assert not queue.renew(lease)
    next_lease = queue.claim("second")
    assert next_lease is not None
    assert not queue.renew(lease)


def test_site_snapshot_is_exact_immutable_and_attempt_fenced(
    repository: Repository,
) -> None:
    queue = Queue(repository.engine)
    queue.accept(COMMAND_TOPIC, "", command("snapshot", context()))
    lease = queue.claim("snapshot-worker")
    assert lease is not None
    body = b"<html>exact public source</html>"
    identifier = queue.save_snapshot(
        lease,
        "https://example.gov/",
        200,
        {"content-type": "text/html", "set-cookie": "not-kept"},
        body,
    )
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT body,headers FROM stage_site_snapshot WHERE snapshot_id=:id"),
            {"id": identifier},
        ).one()
        assert bytes(row.body) == body
        assert row.headers == {"content-type": "text/html"}
    with (
        pytest.raises(Exception, match="ASC_SITE_SNAPSHOT_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text("DELETE FROM stage_site_snapshot"))
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_job SET lease_until=now()-interval '1 second'")
        )
    with pytest.raises(ValueError, match="SNAPSHOT_LEASE_LOST"):
        queue.save_snapshot(lease, "https://example.gov/", 200, {}, body)
