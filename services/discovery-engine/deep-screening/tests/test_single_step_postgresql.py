"""Exercise real exact-target SQL without research or model network calls."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from semantic_fixtures import accepted_event, publication
from sqlalchemy import text

from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import PolicyProjection
from deep_screening.storage import Repository


def test_target_is_selected_before_fifo_and_general_worker_remains_paused(
    repository: Repository,
) -> None:
    policy = publication()
    assert PolicyProjection(repository.engine).ingest(
        encode(policy), topic="policy.published.v4"
    )
    for index in (1, 2):
        event = json.loads(accepted_event(policy["data"]["policy_ref"]))
        event["id"] = str(uuid4())
        event["data"].update(
            {
                "acceptance_id": f"acceptance:{index}",
                "site_id": digest(f"https://site{index}.test/".encode()),
                "site_url": f"https://site{index}.test/",
                "source_job_id": f"advance:{index}",
            }
        )
        event["subject"] = event["data"]["site_id"]
        assert repository.ingest(json.dumps(event).encode())
    with repository.engine.begin() as connection:
        jobs = list(
            connection.execute(
                text("SELECT job_id FROM deep_job ORDER BY created_at,job_id")
            ).scalars()
        )
        request = str(uuid4())
        connection.execute(
            text(
                "INSERT INTO "
                "deep_single_step(request_id,job_id,actor,rationale,request_digest,state)"
                " VALUES(:id,:job,'test','disposable fixture',:digest,'RUNNING')"
            ),
            {"id": request, "job": jobs[1], "digest": digest(b"fixture")},
        )
    assert repository.claim("ordinary-worker", require_subject=True) is None
    assert (
        repository.claim(
            "wrong-target", target_job_id=jobs[0], step_id=request, require_subject=True
        )
        is None
    )
    with pytest.raises(ValueError, match="SINGLE_STEP_ALREADY_RUNNING"):
        repository.command(
            "worker",
            "RESUME",
            repository.desired_state("worker")[1],
            "test",
            "must stay paused",
        )
    lease = repository.claim(
        "exact-worker", target_job_id=jobs[1], step_id=request, require_subject=True
    )
    assert lease is not None and lease.job_id == jobs[1]
    assert lease.selection_source == "MODEL" and not lease.override_previous_stages
    assert lease.admission_source == "ADVANCE_SCREENING"
    assert lease.policy_ref == policy["data"]["policy_ref"]
    assert repository.desired_state("worker")[0] == "PAUSED"
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT state FROM deep_job WHERE job_id=:id"), {"id": jobs[0]}
            ).scalar_one()
            == "PENDING"
        )
