from __future__ import annotations

import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

import base_screening.observability as observability
from base_screening.dashboard_publisher import GrafanaClient, grafana_identifier
from base_screening.observability import (
    ApplicationLogFilter,
    JsonFormatter,
    measured_stage,
)


def test_json_formatter_allows_only_safe_fields() -> None:
    record = logging.LogRecord(
        "base_screening.test",
        logging.INFO,
        __file__,
        1,
        "triage_completed",
        (),
        None,
    )
    record.frontier_id = "frontier-1"  # type: ignore[attr-defined]
    record.outcome = "EXPLORE"  # type: ignore[attr-defined]
    record.endpoint_url = "https://private.example/path"  # type: ignore[attr-defined]
    record.payload = "secret"  # type: ignore[attr-defined]

    document = json.loads(JsonFormatter().format(record))

    assert document["message"] == "triage_completed"
    assert document["frontier_id"] == "frontier-1"
    assert document["outcome"] == "EXPLORE"
    assert "endpoint_url" not in document
    assert "payload" not in document


def test_json_formatter_records_exception_type_without_message() -> None:
    try:
        raise RuntimeError("secret URL and token")
    except RuntimeError:
        record = logging.LogRecord(
            "base_screening.test",
            logging.ERROR,
            __file__,
            1,
            "operation_failed",
            (),
            __import__("sys").exc_info(),
        )

    document = json.loads(JsonFormatter().format(record))

    assert document["exception_type"] == "RuntimeError"
    assert "secret URL and token" not in JsonFormatter().format(record)


def test_otlp_filter_rejects_dependency_records() -> None:
    application = logging.LogRecord(
        "base_screening.triage", logging.INFO, __file__, 1, "done", (), None
    )
    dependency = logging.LogRecord(
        "opentelemetry.exporter", logging.ERROR, __file__, 1, "failed", (), None
    )

    log_filter = ApplicationLogFilter()

    assert log_filter.filter(application) is True
    assert log_filter.filter(dependency) is False


def test_measured_stage_uses_base_screening_log_and_span_names(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    span_names: list[str] = []

    class Span:
        def set_attribute(self, _name: str, _value: object) -> None:
            pass

    class Tracer:
        @contextmanager
        def start_as_current_span(
            self, name: str, **_kwargs: object
        ) -> Generator[Span]:
            span_names.append(name)
            yield Span()

    def get_tracer(_name: str) -> Tracer:
        return Tracer()

    monkeypatch.setattr(observability.trace, "get_tracer", get_tracer)
    caplog.set_level(logging.INFO, logger="base_screening.observability")

    @measured_stage("outbox.publish")
    def run_stage() -> int:
        return 1

    assert run_stage() == 1
    assert span_names == ["base_screening.outbox.publish"]
    messages = [record.getMessage() for record in caplog.records]
    assert "base_screening_stage_completed" in messages
    assert all("crawler" not in message for message in messages)


def test_dashboard_is_owned_and_scopes_every_query() -> None:
    dashboard_path = Path(__file__).parents[1] / "observability" / "dashboard.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))

    assert dashboard["uid"] == "aelev-base-screening"
    assert dashboard["title"] == "DRP - Базовый отсев"
    localizations = next(
        panel
        for panel in dashboard["panels"]
        if panel["title"] == "Локализации политики"
    )
    assert localizations["type"] == "stat"
    assert localizations["targets"] == [
        {
            "refId": "A",
            "expr": (
                'sum(aelev_base_screening_localizations{owner_id="base-screening"})'
            ),
            "legendFormat": "локализаций",
        }
    ]
    queue = next(
        panel
        for panel in dashboard["panels"]
        if panel["title"] == "Очередь и обработка"
    )
    assert queue["options"]["graphMode"] == "none"
    assert queue["targets"][1]["legendFormat"] == "обработка"
    processing_override = queue["fieldConfig"]["overrides"][0]
    assert processing_override["matcher"]["options"] == "обработка"
    mappings = processing_override["properties"][0]["value"][0]["options"]
    assert mappings["0"]["text"] == "выключена"
    assert mappings["1"]["text"] == "включена"
    speed = next(
        panel for panel in dashboard["panels"] if panel["title"] == "Скорость обработки"
    )
    assert speed["gridPos"] == {"x": 0, "y": 0, "w": 24, "h": 8}
    assert all(
        panel["gridPos"]["y"] > 0
        for panel in dashboard["panels"]
        if panel["title"] != "Скорость обработки"
    )
    result = next(
        panel
        for panel in dashboard["panels"]
        if panel["title"] == "Результат базового отсева"
    )
    assert [target["legendFormat"] for target in result["targets"]] == [
        "ожидают решения",
        "решено передать",
        "отсеяны",
    ]
    assert all(
        "aelev_base_screening_frontier_route" in target["expr"]
        for target in result["targets"]
    )
    targets = [
        target for panel in dashboard["panels"] for target in panel.get("targets", [])
    ]
    assert targets
    assert all('owner_id="base-screening"' in target["expr"] for target in targets)
    serialized = json.dumps(dashboard)
    assert "aelev_base_screening_queue_depth" in serialized
    assert "aelev_base_screening_processing_active" in serialized
    assert "aelev_base_screening_processed_last_hour" in serialized
    assert "aelev_base_screening_published_transfers" in serialized
    assert "aelev_base_screening_pending_outbox" not in serialized
    assert "aelev_base_screening_frontier{" not in serialized
    assert "torch" not in serialized.lower()


def test_grafana_client_rejects_non_https_origin(tmp_path: Path) -> None:
    ca = tmp_path / "ca.crt"
    ca.write_text("not-used", encoding="utf-8")

    with pytest.raises(ValueError, match="BSS_GRAFANA_HTTPS_ORIGIN_REQUIRED"):
        GrafanaClient("http://grafana:3000", ca, "secret")


def test_grafana_identifiers_cannot_escape_owner_resources() -> None:
    assert grafana_identifier("aelev-base-screening") == "aelev-base-screening"
    with pytest.raises(ValueError, match="BSS_GRAFANA_IDENTIFIER_INVALID"):
        grafana_identifier("../another-folder")
    with pytest.raises(ValueError, match="BSS_GRAFANA_INFRASTRUCTURE_UID_RESERVED"):
        grafana_identifier("aelev-infrastructure")
