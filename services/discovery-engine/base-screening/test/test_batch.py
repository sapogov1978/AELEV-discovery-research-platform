"""Bounded cohort audit ordering and no replay; no network or live database."""

from __future__ import annotations

import json
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from base_screening.batch import run_batch
from base_screening.repository import Repository
from base_screening.triage import DomainTriager, TriageWorker


def result(value: object, method: str = "scalar_one") -> MagicMock:
    response = MagicMock()
    getattr(response, method).return_value = value
    return response


def fixture_repository(responses: list[MagicMock]) -> MagicMock:
    repository = MagicMock(spec=Repository)
    repository._engine = MagicMock()
    repository.triage_zone_scope = ""
    connection = repository._engine.begin.return_value.__enter__.return_value
    connection.execute.side_effect = responses
    lock = repository._engine.connect.return_value.__enter__.return_value
    lock.execute.return_value.scalar_one.return_value = True
    return repository


def test_audit_commit_precedes_selected_work_and_preserves_the_hard_cap() -> None:
    identifiers = ["frontier-" + str(i) for i in range(10)]
    previous = MagicMock()
    previous.mappings.return_value.one_or_none.return_value = None
    chosen = MagicMock()
    chosen.scalars.return_value = identifiers
    repository = fixture_repository(
        [
            previous,
            result("PAUSED"),
            result(False),
            result(2000),
            chosen,
            MagicMock(),
            MagicMock(),
        ]
    )
    reader = repository._engine.connect.return_value.__enter__.return_value
    reader.execute.return_value.mappings.return_value.one.return_value = {
        "frontier_id": "observed",
        "state": "RECHECK",
        "attempt_count": 1,
    }
    visited: list[str] = []

    def factory(identifier: str, request: str) -> TriageWorker:
        assert repository._engine.begin.return_value.__exit__.call_count == 1
        assert request == request_id
        visited.append(identifier)
        worker = MagicMock(spec=TriageWorker)
        worker.run_once.return_value = True
        return cast(TriageWorker, worker)

    request_id = str(uuid4())
    value = run_batch(
        cast(Repository, repository),
        request_id=request_id,
        seed=str(uuid4()),
        limit=10,
        actor="test-operator",
        rationale="bounded test",
        worker_factory=factory,
    )
    assert visited == identifiers
    assert value["selected_ids"] == identifiers
    assert value["state"] == "COMPLETED"
    transaction = repository._engine.begin.return_value.__enter__.return_value
    queries = transaction.execute.call_args_list
    assert queries[4].args[1]["limit"] == 10
    assert "md5(:seed" in str(queries[4].args[0])
    assert queries[5].args[1]["chosen"] == json.dumps(identifiers)
    previous.mappings.return_value.one_or_none.return_value = {
        "request_digest": queries[5].args[1]["digest"],
        "state": "RUNNING",
        "selected_ids": identifiers,
        "result": None,
    }
    repository._engine.begin.return_value.__enter__.return_value.execute.side_effect = [
        previous
    ]
    blocked_factory = MagicMock()
    repeated = run_batch(
        cast(Repository, repository),
        request_id=request_id,
        seed=cast(str, queries[5].args[1]["seed"]),
        limit=10,
        actor="test-operator",
        rationale="bounded test",
        worker_factory=blocked_factory,
    )
    assert repeated["state"] == "RUNNING"
    blocked_factory.assert_not_called()


@pytest.mark.parametrize("limit", [0, 11, True])
def test_invalid_limit_cannot_construct_a_worker_or_open_storage(limit: int) -> None:
    repository = MagicMock(spec=Repository)
    repository._engine = MagicMock()
    worker = MagicMock()
    with pytest.raises(ValueError, match="BSS_BATCH_REQUEST_INVALID"):
        run_batch(
            cast(Repository, repository),
            request_id=str(uuid4()),
            seed=str(uuid4()),
            limit=limit,
            actor="test",
            rationale="test",
            worker_factory=worker,
        )
    repository._engine.connect.assert_not_called()
    worker.assert_not_called()


def test_running_general_worker_refuses_before_audit_or_network() -> None:
    previous = MagicMock()
    previous.mappings.return_value.one_or_none.return_value = None
    repository = fixture_repository([previous, result("RUNNING"), result(False)])
    factory = MagicMock()
    with pytest.raises(ValueError, match="DRAINED_PAUSE"):
        run_batch(
            cast(Repository, repository),
            request_id=str(uuid4()),
            seed=str(uuid4()),
            limit=10,
            actor="test",
            rationale="test",
            worker_factory=factory,
        )
    factory.assert_not_called()


def test_exact_batch_worker_never_repairs_or_claims_an_unselected_frontier() -> None:
    repository = MagicMock(spec=Repository)
    repository.claim_frontier.return_value = None
    worker = TriageWorker(
        cast(Repository, repository),
        cast(DomainTriager, MagicMock()),
        worker_id="batch-test",
        lease_seconds=120,
        max_attempts=3,
        retry_seconds=300,
        recheck_seconds=600,
        frontier_id_scope="chosen-only",
        batch_request_id="request",
    )
    assert not worker.run_once()
    repository.defer_exhausted_frontier.assert_not_called()
    assert (
        repository.claim_frontier.call_args.kwargs["frontier_id_scope"] == "chosen-only"
    )
    assert repository.claim_frontier.call_args.kwargs["batch_request_id"] == "request"
