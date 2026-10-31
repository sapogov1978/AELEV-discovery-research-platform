# pyright: reportPrivateUsage=false

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zone_ingestion.kafka_topics import OWNED_TOPICS
from zone_ingestion.runtime import (
    _kafka_configuration,
    _kafka_reader_configuration,
    _kafka_transport_configuration,
    _next_czds_sync_after_run,
    _next_daily_utc,
    _provision_topics,
    _required,
    _required_secret_file,
    _retry_delay,
    _validate_database_transport,
)


def test_daily_schedule_uses_fixed_utc_time() -> None:
    assert _next_daily_utc(
        datetime(2026, 9, 13, 0, 14, tzinfo=UTC), hour=0, minute=15
    ) == datetime(2026, 9, 13, 0, 15, tzinfo=UTC)
    assert _next_daily_utc(
        datetime(2026, 9, 13, 7, 0, tzinfo=UTC), hour=7, minute=0
    ) == datetime(2026, 9, 14, 7, 0, tzinfo=UTC)


def test_czds_schedule_wakes_when_a_zone_interval_expires() -> None:
    now = datetime(2026, 10, 3, 7, tzinfo=UTC)
    deadline = datetime(2026, 10, 3, 7, 54, tzinfo=UTC)

    assert _next_czds_sync_after_run(now, deferred_acquisitions=(deadline,)) == deadline


def test_czds_schedule_does_not_skip_a_deadline_during_a_long_run() -> None:
    now = datetime(2026, 10, 3, 8, tzinfo=UTC)
    deadline = datetime(2026, 10, 3, 7, 54, tzinfo=UTC)

    assert _next_czds_sync_after_run(now, deferred_acquisitions=(deadline,)) == now
    assert _next_czds_sync_after_run(now) == datetime(2026, 10, 4, 7, tzinfo=UTC)


def test_czds_schedule_keeps_daily_sync_when_it_is_earlier() -> None:
    now = datetime(2026, 10, 3, 6, tzinfo=UTC)
    later = datetime(2026, 10, 3, 7, 54, tzinfo=UTC)
    assert _next_czds_sync_after_run(now, deferred_acquisitions=(later,)) == datetime(
        2026, 10, 3, 7, tzinfo=UTC
    )


def test_sync_retry_delay_is_bounded_exponential() -> None:
    assert _retry_delay(1, base_seconds=300, maximum_seconds=3600) == 300
    assert _retry_delay(4, base_seconds=300, maximum_seconds=3600) == 2400
    assert _retry_delay(20, base_seconds=300, maximum_seconds=3600) == 3600


def test_required_reads_secret_from_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("value-from-store\n", encoding="utf-8")
    monkeypatch.delenv("AELEV_ZIS_TEST_SECRET", raising=False)
    monkeypatch.setenv("AELEV_ZIS_TEST_SECRET_FILE", str(secret))

    assert _required("AELEV_ZIS_TEST_SECRET") == "value-from-store"


def test_required_rejects_ambiguous_direct_and_file_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("file-value", encoding="utf-8")
    monkeypatch.setenv("AELEV_ZIS_TEST_SECRET", "direct-value")
    monkeypatch.setenv("AELEV_ZIS_TEST_SECRET_FILE", str(secret))

    with pytest.raises(RuntimeError, match="set only one"):
        _required("AELEV_ZIS_TEST_SECRET")


def test_secret_rejects_direct_environment_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_TEST_SECRET", "direct-value")
    monkeypatch.delenv("AELEV_ZIS_TEST_SECRET_FILE", raising=False)

    with pytest.raises(RuntimeError, match="must not be passed directly"):
        _required_secret_file("AELEV_ZIS_TEST_SECRET")


def test_production_kafka_requires_mtls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")

    with pytest.raises(RuntimeError, match="mTLS"):
        _kafka_configuration()


def test_production_kafka_builds_ssl_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_CA_PATH", "/run/identity/ca.pem")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_CLIENT_CERT_PATH", "/run/identity/cert.pem")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_CLIENT_KEY_PATH", "/run/identity/key.pem")

    configuration = _kafka_configuration()

    assert configuration["security.protocol"] == "SSL"
    assert configuration["ssl.key.location"] == "/run/identity/key.pem"


def test_topic_provisioner_uses_separate_admin_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_ADMIN_CA_PATH", "/run/admin/ca.pem")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_ADMIN_CLIENT_CERT_PATH", "/run/admin/cert.pem")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_ADMIN_CLIENT_KEY_PATH", "/run/admin/key.pem")

    configuration = _kafka_transport_configuration(
        client_id="zone-topic-provisioner", admin=True
    )

    assert configuration["ssl.ca.location"] == "/run/admin/ca.pem"
    assert configuration["ssl.key.location"] == "/run/admin/key.pem"


def test_topic_inspector_uses_separate_read_only_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS", "kafka.example:9093")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("AELEV_ZIS_KAFKA_READER_CA_PATH", "/run/reader/ca.pem")
    monkeypatch.setenv(
        "AELEV_ZIS_KAFKA_READER_CLIENT_CERT_PATH", "/run/reader/cert.pem"
    )
    monkeypatch.setenv("AELEV_ZIS_KAFKA_READER_CLIENT_KEY_PATH", "/run/reader/key.pem")

    configuration = _kafka_reader_configuration()

    assert configuration["ssl.ca.location"] == "/run/reader/ca.pem"
    assert configuration["ssl.key.location"] == "/run/reader/key.pem"


def test_topic_provisioner_creates_and_verifies_both_owned_topics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zone_ingestion import runtime

    expected_configuration = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": "8388608",
        "min.insync.replicas": "1",
    }
    created: list[Any] = []

    class Future:
        def __init__(self, value: object = None) -> None:
            self.value = value

        def result(self, timeout: int) -> object:
            assert timeout > 0
            return self.value

    class Admin:
        def __init__(self) -> None:
            self.topics: dict[str, object] = {}

        def list_topics(self, timeout: int) -> object:
            assert timeout == 15
            return SimpleNamespace(topics=self.topics)

        def create_topics(self, topics: list[Any]) -> dict[str, Future]:
            created.extend(topics)
            for topic in topics:
                self.topics[topic.topic] = SimpleNamespace(
                    error=None,
                    partitions={
                        index: SimpleNamespace(replicas=[1])
                        for index in range(topic.num_partitions)
                    },
                )
            return {topic.topic: Future() for topic in topics}

        def describe_configs(self, resources: list[Any]) -> dict[Any, Future]:
            return {
                resource: Future(
                    {
                        key: SimpleNamespace(value=value)
                        for key, value in expected_configuration.items()
                    }
                )
                for resource in resources
            }

    admin = Admin()

    def admin_client(_configuration: dict[str, object]) -> Admin:
        return admin

    monkeypatch.setattr(runtime, "AdminClient", admin_client)
    for name, value in {
        "AELEV_ZIS_ENVIRONMENT": "local",
        "AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS": "kafka:9092",
        "AELEV_ZIS_KAFKA_SECURITY_PROTOCOL": "PLAINTEXT",
        "AELEV_ZIS_TOPIC_PARTITIONS": "6",
        "AELEV_ZIS_TOPIC_REPLICATION_FACTOR": "1",
        "AELEV_ZIS_TOPIC_MAX_MESSAGE_BYTES": "8388608",
        "AELEV_ZIS_TOPIC_MIN_INSYNC_REPLICAS": "1",
    }.items():
        monkeypatch.setenv(name, value)

    _provision_topics()

    assert {topic.topic for topic in created} == set(OWNED_TOPICS)
    assert all(topic.config == expected_configuration for topic in created)


def test_production_database_rejects_disabled_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="sslmode"):
        _validate_database_transport(
            "postgresql+psycopg://zone:secret@postgres/zone?sslmode=disable"
        )


def test_production_database_accepts_verified_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_ENVIRONMENT", "production")

    _validate_database_transport(
        "postgresql+psycopg://zone:secret@postgres/zone?sslmode=verify-full"
    )


def test_export_snapshot_cli_prints_committed_checkpoint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import sys

    from zone_ingestion import runtime, snapshot_export

    def fake_service(_repository: object) -> object:
        return object()

    def fake_export(*_args: object, **_kwargs: object) -> dict[str, int]:
        return {"next_index": 2}

    monkeypatch.setattr(
        sys, "argv", ["zone-ingestion", "export-snapshot", "--zone", "gov"]
    )
    monkeypatch.setattr(runtime, "_repository", lambda: object())
    monkeypatch.setattr(runtime, "_service", fake_service)
    monkeypatch.setattr(snapshot_export, "export", fake_export)
    runtime.main()
    assert json.loads(capsys.readouterr().out) == {"next_index": 2}
