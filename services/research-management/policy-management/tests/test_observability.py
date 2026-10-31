from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from policy_management.dashboard_publisher import GrafanaClient, grafana_identifier
from policy_management.observability import (
    JsonFormatter,
    validate_telemetry_credentials,
)


def test_telemetry_sender_mounts_service_owned_observability_directory() -> None:
    compose_path = Path(__file__).parents[1] / "compose.yml"
    compose = compose_path.read_text(encoding="utf-8")
    telemetry_sender = compose.split(
        "\n  policy-management-telemetry-sender:\n", 1
    )[1].split(
        "\n  policy-management-telemetry-data-init:\n", 1
    )[0]

    assert "source: ./observability\n        target: /etc/aelev" in telemetry_sender
    assert "/etc/aelev/sender.local.json" in telemetry_sender
    assert "AELEV_PMS_TELEMETRY_CONFIG_SOURCE" not in telemetry_sender
    assert "source: ./observability/prometheus.yml" not in telemetry_sender
    assert "source: ./observability/rules.yml" not in telemetry_sender
    assert "test: [CMD, python, -S, /opt/aelev/delivery_health.py]" in telemetry_sender
    assert (
        'restart: "${AELEV_PMS_TELEMETRY_RESTART_POLICY:-on-failure:3}"'
        in telemetry_sender
    )


def test_json_log_contains_trace_safe_fields_but_not_arbitrary_payload() -> None:
    record = logging.LogRecord(
        "policy_management.runtime",
        logging.INFO,
        __file__,
        1,
        "translation_completed",
        (),
        None,
    )
    record.operation = "translation.accept"  # type: ignore[attr-defined]
    record.policy_text = "must-not-leak"  # type: ignore[attr-defined]
    document = json.loads(JsonFormatter().format(record))
    assert document["operation"] == "translation.accept"
    assert "policy_text" not in document
    assert "must-not-leak" not in json.dumps(document)


def test_telemetry_requires_https_and_complete_credentials(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="PMS_TELEMETRY_HTTPS_REQUIRED"):
        validate_telemetry_credentials("http://sender:4318", "", "", "")
    with pytest.raises(RuntimeError, match="PMS_TELEMETRY_CREDENTIAL_MISSING"):
        validate_telemetry_credentials(
            "https://sender:4318",
            str(tmp_path / "missing-ca"),
            str(tmp_path / "missing-cert"),
            str(tmp_path / "missing-key"),
        )


def test_dashboard_is_owned_and_contains_expected_operational_views() -> None:
    dashboard_path = Path(__file__).parents[1] / "observability" / "dashboard.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    serialized = json.dumps(dashboard)
    assert dashboard["uid"] == "aelev-policy-management"
    assert "aelev_pms_translation_execution_seconds_sum" in serialized
    assert "aelev_pms_localization_duration_seconds" not in serialized
    timing = next(panel for panel in dashboard["panels"] if panel["id"] == 4)
    assert timing["title"] == "Время выполнения перевода"
    assert "Нет данных" in timing["description"]
    assert all(" > 0)" in target["expr"] for target in timing["targets"])
    assert "aelev_pms_translation_line_failures_total" in serialized
    assert "policy text" not in serialized.lower()


def test_grafana_client_rejects_non_https_origin(tmp_path: Path) -> None:
    ca = tmp_path / "ca.crt"
    ca.write_text("not-used", encoding="utf-8")
    with pytest.raises(ValueError, match="PMS_GRAFANA_HTTPS_ORIGIN_REQUIRED"):
        GrafanaClient("http://grafana:3000", ca, "secret")


def test_dashboard_separates_localization_and_event_delivery_waiting() -> None:
    dashboard_path = Path(__file__).parents[1] / "observability" / "dashboard.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    panels = {panel["id"]: panel for panel in dashboard["panels"]}
    localization = panels[5]
    delivery = panels[6]
    assert localization["title"] == "Самый долгий незавершённый запрос локализации"
    assert delivery["title"] == "Самое долгое ожидание отправки события в Kafka"
    assert "Возраст ожидания" not in json.dumps(dashboard, ensure_ascii=False)
    assert len(localization["targets"]) == len(delivery["targets"]) == 1
    assert localization["targets"][0]["expr"].startswith(
        "aelev_pms_localization_pending_age_seconds{"
    )
    assert "aelev_pms_outbox_oldest_age_seconds" in delivery["targets"][0]["expr"]
    assert "текущей попытки" in localization["description"]
    assert "подтверждённой отправки" in delivery["description"]
    assert "значение равно 0" in localization["description"]
    assert "значение равно 0" in delivery["description"]


def test_grafana_identifiers_cannot_escape_owner_resources() -> None:
    assert grafana_identifier("aelev-policy-management") == "aelev-policy-management"
    with pytest.raises(ValueError, match="PMS_GRAFANA_IDENTIFIER_INVALID"):
        grafana_identifier("../another-folder")
    with pytest.raises(ValueError, match="PMS_GRAFANA_INFRASTRUCTURE_UID_RESERVED"):
        grafana_identifier("aelev-infrastructure")
