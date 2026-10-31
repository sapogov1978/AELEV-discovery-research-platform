from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from httpx import Response as HttpxResponse
from sqlalchemy import create_engine, insert
from sqlalchemy.pool import StaticPool

from zone_ingestion.api import create_api
from zone_ingestion.auth import OidcAuthenticator, OperatorIdentity
from zone_ingestion.catalog import TldEntry, TldSnapshot
from zone_ingestion.dashboard_publisher import GrafanaClient, grafana_identifier
from zone_ingestion.observability import (
    JsonFormatter,
    validate_telemetry_credentials,
)
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.schema import metadata, outbox_event, zone_revision


def test_json_log_contains_only_declared_safe_fields() -> None:
    record = logging.LogRecord(
        "zone_ingestion.runtime",
        logging.INFO,
        __file__,
        1,
        "zone_revision_completed",
        (),
        None,
    )
    record.zone_name = "gov"  # type: ignore[attr-defined]
    record.credentials = "must-not-leak"  # type: ignore[attr-defined]
    document = json.loads(JsonFormatter().format(record))
    assert document["zone_name"] == "gov"
    assert "credentials" not in document
    assert "must-not-leak" not in json.dumps(document)


def test_telemetry_requires_https_and_complete_credentials(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="ZIS_TELEMETRY_HTTPS_REQUIRED"):
        validate_telemetry_credentials("http://sender:4318", "", "", "")
    with pytest.raises(RuntimeError, match="ZIS_TELEMETRY_CREDENTIAL_MISSING"):
        validate_telemetry_credentials(
            "https://sender:4318",
            str(tmp_path / "missing-ca"),
            str(tmp_path / "missing-cert"),
            str(tmp_path / "missing-key"),
        )


class _Authenticator(OidcAuthenticator):
    def __init__(self) -> None:
        pass

    def authenticate(self, bearer_token: str) -> OperatorIdentity:
        assert bearer_token == "token"
        return OperatorIdentity(
            subject="operator",
            roles=frozenset({"discovery.zone.operator"}),
        )


class _TopicInspector:
    def topics(self) -> dict[str, object]:
        return {
            "owner": "ZONE_INGESTION",
            "topics": [
                {
                    "name": "discovery.domain-delegation-deltas.v1",
                    "event_type": "com.aelev.domain-delegation-delta-batch.v1",
                    "purpose": "Изменения делегаций.",
                    "available": True,
                    "partition_count": 1,
                    "replication_factor": 1,
                    "message_count": 2,
                    "configuration": {"retention.ms": "-1"},
                    "partitions": [
                        {
                            "partition": 0,
                            "leader": 1,
                            "replicas": [1],
                            "in_sync_replicas": [1],
                            "low_watermark": 0,
                            "high_watermark": 2,
                            "message_count": 2,
                        }
                    ],
                }
            ],
            "observed_at": "2026-10-14T06:00:00+00:00",
        }

    def messages(
        self,
        topic_name: str,
        *,
        partition: int,
        offset: int | None,
        limit: int,
        include_payload: bool,
    ) -> dict[str, object]:
        assert topic_name == "discovery.domain-delegation-deltas.v1"
        assert partition == 0
        assert offset is None
        assert limit == 1
        assert include_payload
        return {
            "topic": topic_name,
            "event_type": "com.aelev.domain-delegation-delta-batch.v1",
            "partition": 0,
            "low_watermark": 0,
            "high_watermark": 2,
            "requested_offset": 1,
            "next_offset": 2,
            "messages": [
                {
                    "partition": 0,
                    "offset": 1,
                    "timestamp_type": 1,
                    "timestamp": "2026-10-14T06:00:00+00:00",
                    "key": "gov",
                    "size_bytes": 100,
                    "event": {
                        "id": "event-1",
                        "type": "com.aelev.domain-delegation-delta-batch.v1",
                    },
                    "payload": {"id": "event-1", "data": {"changes": []}},
                }
            ],
            "observed_at": "2026-10-14T06:00:00+00:00",
        }


def test_swagger_bootstraps_own_pkce_sso_without_persisting_tokens() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    api = TestClient(
        create_api(
            repository,
            authenticator=None,
            oidc_issuer="https://identity.example/realms/aelev",
            oidc_client_id="zone-ingestion-swagger",
        )
    )
    get = cast(
        Callable[[str], HttpxResponse],
        api.get,  # pyright: ignore[reportUnknownMemberType]
    )

    page = get("/docs")
    script = get("/docs/init.js")

    assert page.status_code == 200
    assert "./docs/assets/swagger-ui-bundle.js" in page.text
    assert script.status_code == 200
    assert "zone-ingestion-swagger" in script.text
    assert "code_challenge_method" in script.text
    assert 'response_mode: "fragment"' in script.text
    assert "window.location.hash" in script.text
    assert "window.location.search" not in script.text
    assert 'request.headers.Authorization = "Bearer " + accessToken' in script.text
    assert "response.status === 401" in script.text
    assert "reauthorizationStarted = true" in script.text
    assert "void beginAuthorization().catch(showError)" in script.text
    assert "persistAuthorization: false" in script.text
    assert "sessionStorage" not in script.text
    assert "localStorage" not in script.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_openapi_groups_operations_into_ordered_owner_sections() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)

    schema = create_api(
        repository,
        authenticator=None,
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="zone-ingestion-swagger",
    ).openapi()

    assert [tag["name"] for tag in schema["tags"]] == [
        "default",
        "zones",
        "runs",
        "processes",
        "publication",
        "topics",
        "metrics",
    ]
    for path, path_item in schema["paths"].items():
        expected_tag = (
            "metrics"
            if path == "/metrics"
            else (
                "default"
                if path in {"/healthz", "/readyz"}
                else (
                    "publication"
                    if path == "/publication"
                    else (
                        "topics"
                        if path.startswith("/topics")
                        else (
                            "zones"
                            if path.startswith("/zones")
                            else (
                                "processes" if path.startswith("/processes") else "runs"
                            )
                        )
                    )
                )
            )
        )
        for operation in path_item.values():
            assert operation["tags"] == [expected_tag]

    for path_item in schema["paths"].values():
        for operation in path_item.values():
            parameters = operation.get("parameters", [])
            assert all(
                parameter["name"] != "Idempotency-Key" for parameter in parameters
            )
    assert "/zones/{zone_name}/enable" not in schema["paths"]
    assert "/zones/{zone_name}/disable" not in schema["paths"]
    assert "/events" not in schema["paths"]


def test_operator_can_inspect_owned_topics_and_one_full_message() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    client = TestClient(
        create_api(
            repository,
            topic_inspector=_TopicInspector(),
            authenticator=_Authenticator(),
            oidc_issuer="https://identity.example/realms/aelev",
            oidc_client_id="zone-ingestion-swagger",
        )
    )
    get = cast(
        Callable[..., HttpxResponse],
        client.get,  # pyright: ignore[reportUnknownMemberType]
    )

    topics = get("/topics", headers={"Authorization": "Bearer token"})
    message = get(
        "/topics/discovery.domain-delegation-deltas.v1/messages",
        params={"partition": 0, "limit": 1, "include_payload": "true"},
        headers={"Authorization": "Bearer token"},
    )

    assert topics.status_code == 200
    assert topics.json()["topics"][0]["message_count"] == 2
    assert message.status_code == 200
    assert message.json()["messages"][0]["payload"]["id"] == "event-1"


def test_operator_changes_zone_state_without_supplying_technical_key() -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101400",
            digest="sha256:" + "1" * 64,
            entries=(TldEntry("gov"),),
        )
    )
    api = TestClient(
        create_api(
            repository,
            authenticator=_Authenticator(),
            oidc_issuer="https://identity.example/realms/aelev",
            oidc_client_id="zone-ingestion-swagger",
        )
    )
    post = cast(
        Callable[..., HttpxResponse],
        api.post,  # pyright: ignore[reportUnknownMemberType]
    )

    response = post(
        "/zones/gov/state",
        headers={"Authorization": "Bearer token"},
        json={"action": "ENABLE"},
    )

    assert response.status_code == 200
    assert response.json()["zone_name"] == "gov"
    assert response.json()["enabled"] is True


def test_metrics_report_latest_processed_zone_files_and_persisted_changes() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101300",
            digest="sha256:" + "1" * 64,
            entries=(TldEntry("gov"), TldEntry("com")),
        )
    )
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(zone_revision),
            [
                {
                    "revision_id": "gov-old",
                    "zone_name": "gov",
                    "provider_revision": "old",
                    "state": "PUBLISHED",
                    "delegation_count": 16_000,
                    "added_delta_count": 16_000,
                    "removed_delta_count": 0,
                    "nameservers_changed_delta_count": 0,
                    "reintroduced_delta_count": 0,
                    "committed_at": now - timedelta(days=1),
                    "published_at": now - timedelta(days=1),
                    "started_at": now - timedelta(days=1),
                },
                {
                    "revision_id": "gov-current",
                    "zone_name": "gov",
                    "provider_revision": "current",
                    "state": "OUTBOX_READY",
                    "delegation_count": 16_877,
                    "added_delta_count": 900,
                    "removed_delta_count": 23,
                    "nameservers_changed_delta_count": 0,
                    "reintroduced_delta_count": 0,
                    "committed_at": now,
                    "published_at": None,
                    "started_at": now,
                },
            ],
        )
        connection.execute(
            insert(outbox_event).values(
                event_id="event-1",
                revision_id="gov-current",
                aggregate_key="gov",
                topic="discovery.domain-delegation-deltas.v1",
                event_type="DomainDelegationDeltaBatch",
                payload={"data": {"changes": []}},
                payload_digest="sha256:" + "2" * 64,
                created_at=now - timedelta(seconds=30),
            )
        )

    snapshot = repository.metrics_snapshot()

    assert snapshot["processed_zones"] == 1
    assert snapshot["authoritative_delegations"] == 16_877
    assert snapshot["pending_outbox"] == 1
    assert snapshot["outbox_oldest_age_seconds"] >= 30
    assert snapshot["delegation_changes"] == {
        "ADDED": 16_900,
        "REMOVED": 23,
        "NAMESERVERS_CHANGED": 0,
        "REINTRODUCED": 0,
    }
    assert abs(snapshot["last_processed_timestamp_seconds"] - now.timestamp()) < 0.001
    assert (
        abs(
            snapshot["last_published_timestamp_seconds"]
            - (now - timedelta(days=1)).timestamp()
        )
        < 0.001
    )


def test_dashboard_is_owned_and_contains_primary_zone_result() -> None:
    dashboard_path = Path(__file__).parents[1] / "observability" / "dashboard.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    serialized = json.dumps(dashboard)
    assert dashboard["uid"] == "aelev-zone-ingestion"
    assert "aelev_zone_ingestion_authoritative_delegations" in serialized
    assert "aelev_zone_ingestion_outbox_oldest_age_seconds" in serialized
    assert "base-screening" not in serialized


def test_grafana_client_rejects_non_https_origin(tmp_path: Path) -> None:
    ca = tmp_path / "ca.crt"
    ca.write_text("not-used", encoding="utf-8")
    with pytest.raises(ValueError, match="ZIS_GRAFANA_HTTPS_ORIGIN_REQUIRED"):
        GrafanaClient("http://grafana:3000", ca, "secret")


def test_grafana_identifiers_cannot_escape_owner_resources() -> None:
    assert grafana_identifier("aelev-zone-ingestion") == "aelev-zone-ingestion"
    with pytest.raises(ValueError, match="ZIS_GRAFANA_IDENTIFIER_INVALID"):
        grafana_identifier("../another-folder")
    with pytest.raises(ValueError, match="ZIS_GRAFANA_INFRASTRUCTURE_UID_RESERVED"):
        grafana_identifier("aelev-infrastructure")
