"""Audit before dispatch and fail closed without enabling general processing."""

from __future__ import annotations

from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from deep_screening import single_step
from deep_screening.model_connector import ModelConnector
from deep_screening.research import GatewayClient
from deep_screening.storage import Repository


def response(value: object) -> MagicMock:
    result = MagicMock()
    result.scalar_one.return_value = value
    return result


@pytest.mark.parametrize("decision", ["SUITABLE", "UNSUITABLE"])
@pytest.mark.parametrize("selection_source", ["MODEL", "OPERATOR"])
def test_exact_dispatch_follows_durable_audit_without_forcing_a_positive(
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    selection_source: str,
) -> None:
    repository = MagicMock(spec=Repository)
    repository.engine = MagicMock()
    lock = repository.engine.connect.return_value.__enter__.return_value
    lock.execute.return_value.scalar_one.return_value = True
    connection = repository.engine.begin.return_value.__enter__.return_value
    previous, actual = MagicMock(), MagicMock()
    previous.mappings.return_value.one_or_none.return_value = None
    actual.mappings.return_value.one.return_value = {
        "job_id": "exact-job",
        "state": "COMPLETED",
        "decision": decision,
        "result": {
            "selection": {"source": selection_source, "verdict": decision},
            "enrichment": {"source": "MODEL", "state": "COMPLETED"},
        },
        "error_code": None,
    }
    connection.execute.side_effect = [
        previous,
        response("PAUSED"),
        response(False),
        response(True),
        MagicMock(),
        actual,
        response(False),
        MagicMock(),
    ]
    called: list[dict[str, object]] = []

    def execute(*_args: object, **kwargs: object) -> bool:
        assert repository.engine.begin.return_value.__exit__.call_count == 1
        called.append(kwargs)
        return True

    monkeypatch.setattr(single_step, "run_once", execute)
    request_id = str(uuid4())
    value = single_step.step(
        cast(Repository, repository),
        request_id,
        "exact-job",
        "test",
        "normal automatic pipeline",
        cast(ModelConnector, object()),
        cast(GatewayClient, object()),
    )
    assert called == [{"target_job_id": "exact-job", "step_id": request_id}]
    assert value["state"] == (
        "COMPLETED" if selection_source == "MODEL" else "INCOMPLETE"
    )
    result = cast(dict[str, object], value["result"])
    assert cast(dict[str, object], result["job"])["decision"] == decision
    assert result["processing_enabled"] is False
    assert result["user_confirmation_required"] is (
        decision == "SUITABLE" and selection_source == "MODEL"
    )
    assert result["genuine_positive_candidate"] is (
        decision == "SUITABLE" and selection_source == "MODEL"
    )
    insertion = connection.execute.call_args_list[4].args[1]
    previous.mappings.return_value.one_or_none.return_value = {
        "request_digest": insertion["digest"],
        "state": "RUNNING",
        "result": None,
    }
    connection.execute.side_effect = [previous, response(False)]
    value = single_step.step(
        cast(Repository, repository),
        request_id,
        "exact-job",
        "test",
        "normal automatic pipeline",
        cast(ModelConnector, object()),
        cast(GatewayClient, object()),
    )
    assert value["state"] == "RUNNING"
    assert len(called) == 1


@pytest.mark.parametrize(
    "running,busy,eligible",
    [("RUNNING", False, True), ("PAUSED", True, True), ("PAUSED", False, False)],
)
def test_no_dispatch_for_unpaused_busy_or_ineligible_job(
    monkeypatch: pytest.MonkeyPatch, running: str, busy: bool, eligible: bool
) -> None:
    repository = MagicMock(spec=Repository)
    repository.engine = MagicMock()
    lock = repository.engine.connect.return_value.__enter__.return_value
    lock.execute.return_value.scalar_one.return_value = True
    previous = MagicMock()
    previous.mappings.return_value.one_or_none.return_value = None
    repository.engine.begin.return_value.__enter__.return_value.execute.side_effect = [
        previous,
        response(running),
        response(busy),
        response(eligible),
    ]
    dispatch = MagicMock()
    monkeypatch.setattr(single_step, "run_once", dispatch)
    with pytest.raises(ValueError, match="DSS_SINGLE_STEP_"):
        single_step.step(
            cast(Repository, repository),
            str(uuid4()),
            "target",
            "test",
            "test",
            cast(ModelConnector, object()),
            cast(GatewayClient, object()),
        )
    dispatch.assert_not_called()
