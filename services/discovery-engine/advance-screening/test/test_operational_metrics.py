"""Owner metrics and folder-scoped publication without real deployment secrets."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_training import human_label

import advance_screening.api as api_module
from advance_screening.api import create_app
from advance_screening.dashboard_publisher import GrafanaClient, GrafanaError
from advance_screening.operational_metrics import observe, render
from advance_screening.repository import Repository
from advance_screening.training import TrainingService

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def sample() -> dict[str, Any]:
    return {
        "measured_at": NOW.isoformat(),
        "refresh_error": None,
        "processing": {"processing_enabled": False, "processing_requested": False},
        "jobs": {
            "counts": [
                {"state": "PENDING", "count": 19},
                {"state": "COMPLETED", "count": 3},
            ],
            "queue": {"depth": 19, "operator_required": 2},
            "handoffs": {"published_jobs": 1},
            "outcomes": {"rejected": 2},
            "activity": {
                "processed_jobs": 3,
                "completed_last_hour": 2,
                "completed_last_24_hours": 24,
            },
            "items": [
                {"url": "https://not-a-metric.invalid/", "text": "private-material"}
            ],
        },
        "model": {
            "labels": {"eligible_count": 3, "positive_count": 1, "negative_count": 2},
            "training": {"active": False, "trainer_available": True},
            "model": {
                "status": "STAND_HEURISTIC",
                "info": {
                    "name": "Qwen/Qwen3-8B",
                    "quantization": "Q4_K_M",
                    "version": "release-1",
                    "admission_status": "STAND_HEURISTIC",
                    "quality_admitted": False,
                },
            },
        },
    }


def test_metrics_match_operator_counts_and_keep_pause_distinct_from_backlog() -> None:
    result = render(sample(), now=NOW)
    for line in (
        "aelev_asc_processing_enabled 0",
        "aelev_asc_queue_depth 19",
        "aelev_asc_operator_required 2",
        "aelev_asc_received_jobs 22",
        "aelev_asc_published_jobs 1",
        "aelev_asc_rejected_jobs 2",
        "aelev_asc_processed_last_hour 2",
        "aelev_asc_processed_per_hour_24h 1.0",
        "aelev_asc_model_quality_admitted 0",
        "aelev_asc_training_eligible_count 3",
    ):
        assert line in result.splitlines()
    assert "private-material" not in result
    assert "not-a-metric" not in result


def test_received_metric_uses_intake_without_losing_withdrawal_history() -> None:
    value = sample()
    value["jobs"]["counts"].append({"state": "CANCELLED", "count": 30})
    value["jobs"]["intake"] = {
        "received_jobs": 22,
        "withdrawn_unfinished_jobs": 30,
    }
    result = render(value, now=NOW).splitlines()
    assert "aelev_asc_received_jobs 22" in result
    assert "aelev_asc_received_jobs 52" not in result
    assert "aelev_asc_withdrawn_unfinished_jobs 30" in result


def test_stale_or_failed_snapshot_keeps_values_with_unhealthy_flag() -> None:
    value = sample()
    result = render(value, now=NOW + timedelta(seconds=61))
    assert "aelev_asc_observation_refresh_ok 0" in result
    assert "aelev_asc_queue_depth 19" in result
    value["refresh_error"] = "OperationalError"
    assert "aelev_asc_observation_refresh_ok 0" in render(value, now=NOW)


def test_unknown_eligible_count_is_absent_not_zero() -> None:
    value = sample()
    value["model"]["labels"]["eligible_count"] = None
    assert "aelev_asc_training_eligible_count" not in render(value, now=NOW)


def test_observe_reuses_exact_canonical_sources_without_fetching_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = Mock(spec=Repository)
    repository.engine = Mock()
    repository.jobs.return_value = sample()["jobs"]
    repository.processing.return_value = sample()["processing"]
    status = Mock(return_value=sample()["model"])
    monkeypatch.setattr(TrainingService, "status", status)
    result = observe(repository)
    repository.jobs.assert_called_once_with(limit=0)
    assert result["jobs"]["handoffs"]["published_jobs"] == 1
    status.assert_called_once()


def test_scrapes_render_snapshot_without_database_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = Mock(spec=Repository)
    repository.owner = "advance-screening"
    repository.engine = Mock()
    repository.processes = Mock()
    monkeypatch.setattr(api_module, "DeliveryJournal", Mock())
    monkeypatch.setattr(api_module, "PostgresSnapshotStore", Mock())

    class Snapshot:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def warm(self) -> None:
            pass

        def close(self) -> None:
            pass

        def get(self) -> dict[str, Any]:
            return sample()

    monkeypatch.setattr(api_module, "DeliverySnapshot", Snapshot)
    app = create_app(
        repository, Mock(), issuer="https://identity.invalid", client_id="fixture"
    )
    with TestClient(app) as browser:
        assert browser.get("/metrics").status_code == 200
        assert browser.get("/metrics").status_code == 200
    repository.jobs.assert_not_called()
    repository.processing.assert_not_called()
    repository.engine.connect.assert_not_called()


def test_real_projections_keep_positive_decision_separate_from_kafka_publication(
    repository: Repository,
) -> None:
    human_label(repository, "metrics-positive", True)
    human_label(repository, "metrics-negative", False)
    value = observe(repository)
    assert value["jobs"]["queue"] == {"depth": 0, "operator_required": 0}
    assert value["jobs"]["handoffs"]["published_jobs"] == 0
    assert value["jobs"]["outcomes"]["rejected"] == 1
    assert value["model"]["labels"]["eligible_count"] == 2
    assert value["model"]["labels"]["positive_count"] == 1
    assert value["model"]["labels"]["negative_count"] == 1
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE stage_outbox SET published_at=now() WHERE job_id=:job"),
            {"job": "metrics-positive"},
        )
    assert observe(repository)["jobs"]["handoffs"]["published_jobs"] == 1


def test_dashboard_is_owner_scoped_and_exposes_age_without_rewriting_time() -> None:
    dashboard = json.loads((ROOT / "observability/dashboard.json").read_text())
    assert dashboard["uid"] == "aelev-advance-screening"
    for panel in dashboard["panels"]:
        assert panel["datasource"]["uid"] == "aelev-prometheus"
        for target in panel["targets"]:
            assert 'owner_id="advance-screening"' in target["expr"]
            if panel["type"] == "stat":
                assert target["instant"] is True
    freshness = next(
        panel
        for panel in dashboard["panels"]
        if panel["title"] == "Давность наблюдения"
    )
    assert "time() - last_over_time" in freshness["targets"][0]["expr"]
    assert not any(
        "or vector(0)" in target["expr"]
        for panel in dashboard["panels"]
        for target in panel["targets"]
    )


def publisher() -> GrafanaClient:
    return object.__new__(GrafanaClient)


def test_publisher_rejects_other_folder_or_dashboard_before_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = publisher()
    call = Mock()
    monkeypatch.setattr(client, "call", call)
    for folder, uid in (
        ("base-screening", "aelev-advance-screening"),
        ("advance-screening", "foreign"),
    ):
        with pytest.raises(GrafanaError, match="EXACT_OWNER_SCOPE"):
            client.publish(folder, {"uid": uid})
    call.assert_not_called()


def test_existing_dashboard_in_foreign_folder_is_not_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = publisher()
    call = Mock(
        side_effect=[
            {},
            {"meta": {"folderUid": "foreign"}, "dashboard": {"id": 7, "version": 3}},
        ]
    )
    monkeypatch.setattr(client, "call", call)
    with pytest.raises(GrafanaError, match="OWNED_BY_OTHER_FOLDER"):
        client.publish("advance-screening", {"uid": "aelev-advance-screening"})
    assert call.call_count == 2


def test_publication_updates_exact_existing_version_without_blind_overwrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = publisher()
    call = Mock(
        side_effect=[
            {},
            {
                "meta": {"folderUid": "advance-screening"},
                "dashboard": {"id": 7, "version": 3},
            },
            {"status": "success", "uid": "aelev-advance-screening"},
        ]
    )
    monkeypatch.setattr(client, "call", call)
    client.publish("advance-screening", {"uid": "aelev-advance-screening"})
    method, path, body = call.call_args.args
    assert (method, path) == ("POST", "/api/dashboards/db")
    assert body["dashboard"]["id"] == 7 and body["dashboard"]["version"] == 3
    assert body["overwrite"] is False
