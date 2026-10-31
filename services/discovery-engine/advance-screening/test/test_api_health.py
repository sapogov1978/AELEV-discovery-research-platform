"""API liveness follows the event loop, not the availability of PostgreSQL."""

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError
from test_installation_plan import public_plan
from test_preview import client

from advance_screening import api, health, health_signal
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import resolve


def setup_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_ASC_HEALTH_ROLE", "api")
    monkeypatch.setattr(health, "ROOT", tmp_path)

    def identity(pid: int) -> str:
        return f"software-process:{pid}"

    monkeypatch.setattr(health, "process_identity", identity)
    monkeypatch.setattr(health_signal, "process_identity", identity)


def test_live_api_stays_live_when_storage_readiness_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_marker(tmp_path, monkeypatch)
    browser, repository = client(frozenset())
    repository.engine = Mock()
    monkeypatch.setattr(api, "DeliveryJournal", Mock())
    monkeypatch.setattr(api, "PostgresSnapshotStore", Mock())
    snapshots = [Mock(), Mock()]
    monkeypatch.setattr(api, "DeliverySnapshot", Mock(side_effect=snapshots))
    with browser:
        assert health.healthy()
        assert health_signal.healthy(root=str(tmp_path))
        assert browser.get("/readyz").status_code == 200
        repository.verify_schema.side_effect = SQLAlchemyError(
            "software-only unavailable storage"
        )
        assert browser.get("/readyz").status_code == 503
        before = repository.verify_schema.call_count
        assert health.healthy()
        assert health.healthy()
        assert health_signal.healthy(root=str(tmp_path))
        assert repository.verify_schema.call_count == before
        assert browser.get("/healthz").status_code == 200
        repository.close.assert_not_called()
    assert not (tmp_path / "api.json").exists()
    assert not (tmp_path / "api.signal").exists()
    assert not health.healthy()
    repository.close.assert_called_once()
    for snapshot in snapshots:
        snapshot.close.assert_called_once()


def test_initial_schema_barrier_does_not_emit_a_false_live_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_marker(tmp_path, monkeypatch)
    browser, repository = client(frozenset())
    repository.verify_schema.side_effect = SQLAlchemyError("schema not ready")
    with pytest.raises(SQLAlchemyError), browser:
        pytest.fail("startup passed an unverified schema")
    assert not (tmp_path / "api.json").exists()


def test_heartbeat_uses_only_current_event_loop_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish = Mock()
    monkeypatch.setattr(api, "publish_health", publish)
    monkeypatch.setattr(api, "monotonic", lambda: 100.0)

    async def cancel_after_first_progress(seconds: float) -> None:
        assert seconds == 5
        raise asyncio.CancelledError()

    monkeypatch.setattr(api.asyncio, "sleep", cancel_after_first_progress)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(api.api_heartbeat("software-worker"))
    publish.assert_called_once_with("api", "software-worker", 100.0)


def test_canonical_api_probe_reads_local_signal_without_http_or_database() -> None:
    compiled = resolve(Plan.model_validate(public_plan()))
    service = compiled["services"]["advance-screening-api"]
    assert service["environment"]["AELEV_ASC_HEALTH_ROLE"] == "api"
    assert service["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-S",
        "-m",
        "advance_screening.health_signal",
    ]
    assert service["healthcheck"]["interval"] == "10s"
    assert service["healthcheck"]["timeout"] == "3s"
    assert service["healthcheck"]["retries"] == 12
