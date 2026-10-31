"""The existing SQL barrier spans stops, not the following full snapshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

from advance_screening import installation_training_guard as guard


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "database"
    root.mkdir()
    # No real identity or endpoint is used by this in-memory repository fixture.
    (root / "url").write_text(
        "postgresql+psycopg://advance_screening@fixture/advance_screening"
    )
    (root / "password").write_text("fixture-only")
    repository = MagicMock()
    active = repository.engine.connect.return_value.__enter__.return_value
    queries: list[str] = []
    state: dict[str, Any] = {"locked": True, "training": False, "worker": "PAUSED"}

    def execute(query: Any, parameters: Any = None) -> Mock:
        sql = str(query)
        queries.append(sql)
        if "pg_try_advisory_xact_lock" in sql:
            assert parameters == {"key": "advance-screening:training-request"}
            value = state["locked"]
        elif sql == guard.TRAINING_HOLD_SQL:
            value = state["training"]
        elif "SELECT desired_state" in sql:
            value = state["worker"]
        else:
            assert sql.startswith("SET ")
            value = None
        return Mock(scalar_one=Mock(return_value=value))

    active.execute.side_effect = execute
    monkeypatch.setattr(guard, "connection", Mock(return_value=({}, "")))
    monkeypatch.setattr(guard, "Repository", Mock(return_value=repository))
    return dict(
        root=root, repository=repository, active=active, queries=queries, state=state
    )


def test_guard_keeps_one_read_only_transaction_and_closes_before_return(
    fixture: dict[str, Any],
) -> None:
    with guard.training_guard(fixture["root"]) as check:
        fixture["repository"].verify_schema.assert_called_once_with()
        assert not fixture["repository"].close.called
        check()
        assert not fixture["active"].commit.called
    assert fixture["queries"][:3] == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout='3s'",
        "SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))",
    ]
    assert fixture["queries"].count(guard.TRAINING_HOLD_SQL) == 3
    fixture["repository"].close.assert_called_once_with()
    fixture["repository"].engine.connect.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("locked", False, "BUSY"),
        ("training", True, "ACTIVE"),
        ("worker", "RUNNING", "QUEUE_NOT_PAUSED"),
    ],
)
def test_busy_or_active_training_never_enters_stop_scope(
    fixture: dict[str, Any],
    field: str,
    value: Any,
    code: str,
) -> None:
    fixture["state"][field] = value
    with (
        pytest.raises(ValueError, match="QUIESCENCE_" + code),
        guard.training_guard(fixture["root"]),
    ):
        pytest.fail("must not stop any predecessor")
    fixture["repository"].close.assert_called_once_with()


def test_connection_loss_never_returns_a_successful_guard(
    fixture: dict[str, Any],
) -> None:
    with (
        pytest.raises(ValueError, match="QUIESCENCE_DATABASE_UNAVAILABLE"),
        guard.training_guard(fixture["root"]) as check,
    ):
        fixture["active"].execute.side_effect = OperationalError(
            "fixture", {}, Exception()
        )
        check()
    fixture["repository"].close.assert_called_once_with()


def test_exit_checks_fresh_commands_and_closes_on_drift(
    fixture: dict[str, Any],
) -> None:
    with (
        pytest.raises(ValueError, match="QUEUE_NOT_PAUSED"),
        guard.training_guard(fixture["root"]),
    ):
        fixture["state"]["worker"] = "RUNNING"
    fixture["repository"].close.assert_called_once_with()


def test_inherited_libpq_options_rejected_before_credentials(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PGHOST", "foreign")
    with (
        pytest.raises(ValueError, match="INHERITED_OPTIONS_FORBIDDEN"),
        guard.training_guard(fixture["root"]),
    ):
        pytest.fail("must not connect")
    assert not guard.connection.called  # type: ignore[attr-defined]
