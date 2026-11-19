"""Independent API, Kafka consumers, outbox, and migration entrypoint."""

# pyright: reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownParameterType=false

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import uvicorn
from confluent_kafka import Consumer, KafkaError, KafkaException, Message, Producer
from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

from alembic import command
from alembic.config import Config
from policy_management import heartbeat as health
from policy_management.api import create_app
from policy_management.auth import OidcAuthenticator
from policy_management.contracts import (
    LEGACY_LOCALIZATION_REQUEST_TOPIC,
    LEGACY_TRANSLATION_RESULT_TOPIC,
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_RESULT_TOPIC,
    POLICY_PUBLISHED_TOPIC,
    TRANSLATION_RESULT_TOPIC,
    validate_event,
)
from policy_management.environment import (
    database_url,
    ensure_database_transport,
    ensure_kafka_transport,
    ensure_oidc_transport,
    required,
    secure_file,
)
from policy_management.local_health import ROLES as HEALTH_ROLES
from policy_management.observability import (
    configure_logging,
    configure_telemetry,
    measured_stage,
    validate_telemetry_credentials,
)
from policy_management.operator_network import api_tls_files
from policy_management.repository import Repository
from policy_management.schema_release import release

LOGGER = logging.getLogger(__name__)


def record_delivery(
    error: KafkaError | None,
    _message: Message,
    *,
    target: list[KafkaError | None],
) -> None:
    """Collect one delivery outcome for the exact flushed message."""
    target.append(error)


def kafka_configuration(client_id: str, *, admin: bool = False) -> dict[str, object]:
    """Build Kafka configuration exclusively from PMS settings."""
    ensure_kafka_transport()
    configuration: dict[str, object] = {
        "bootstrap.servers": required("AELEV_PMS_KAFKA_BOOTSTRAP_SERVERS"),
        "client.id": "pms-" + client_id + "-" + os.environ.get("HOSTNAME", "local"),
        "security.protocol": required("AELEV_PMS_KAFKA_SECURITY_PROTOCOL").upper(),
    }
    if configuration["security.protocol"] == "SSL":
        credential_prefix = "AELEV_PMS_KAFKA_ADMIN_" if admin else "AELEV_PMS_KAFKA_"
        for target, source in {
            "ssl.ca.location": credential_prefix + "CA_FILE",
            "ssl.certificate.location": credential_prefix + "CLIENT_CERT_FILE",
            "ssl.key.location": credential_prefix + "CLIENT_KEY_FILE",
        }.items():
            configuration[target] = secure_file(
                source, private=target == "ssl.key.location"
            )
    return configuration


def repository() -> Repository:
    """Create the repository without any translation implementation configuration."""
    ensure_database_transport()
    return Repository(
        database_url(),
        max_event_bytes=int(required("AELEV_PMS_TOPIC_MAX_MESSAGE_BYTES")),
        unsupported_language_recheck_seconds=int(
            required("AELEV_PMS_UNSUPPORTED_LANGUAGE_RECHECK_SECONDS")
        ),
    )


def run_consumer(
    repo: Repository,
    *,
    topic: str | tuple[str, ...],
    group: str,
    event_name: str,
    accept: Callable[[bytes, str, int, int], object],
) -> None:
    consumer = Consumer(
        {
            **kafka_configuration("consumer"),
            "group.id": group,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "isolation.level": "read_committed",
        }
    )
    topics = list(topic) if isinstance(topic, tuple) else [topic]
    if topic == TRANSLATION_RESULT_TOPIC:
        topics.append(LEGACY_TRANSLATION_RESULT_TOPIC)
    consumer.subscribe(topics)
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _sig, _frame: stopped.set())
    try:
        while not stopped.is_set():
            health.progress()
            with health.operation("kafka"):
                message = consumer.poll(1)
            if message is None:
                continue
            if message.error() is not None:
                raise KafkaException(message.error())
            with measured_stage(
                "kafka.consume",
                event_type=event_name,
                topic=message.topic(),
                partition=message.partition(),
                offset=message.offset(),
            ):
                raw = message.value() or b""
                payload = json.loads(raw)
                localization_major = str(payload["data"]["schema_version"]).split(
                    ".", 1
                )[0]
                name = (
                    "TranslationCompleted"
                    if event_name == "TranslationCompletedV2"
                    and payload["data"]["schema_version"] == "1.0.0"
                    else (
                        f"PolicyLocalizationRequestedV{localization_major}"
                        if event_name == "PolicyLocalizationRequested"
                        else event_name
                    )
                )
                validate_event(name, payload)
                with health.operation():
                    accept(raw, message.topic(), message.partition(), message.offset())
                with health.operation("kafka"):
                    consumer.commit(message=message, asynchronous=False)
    finally:
        consumer.close()


def run_outbox(repo: Repository) -> None:
    producer = Producer(
        {
            **kafka_configuration("outbox"),
            "enable.idempotence": True,
            "acks": "all",
        }
    )
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _sig, _frame: stopped.set())
    while not stopped.is_set():
        health.progress()
        with health.operation():
            rows = repo.pending_outbox()
        if not rows:
            health.wait(stopped, 0.5)
            continue
        for row in rows:
            with measured_stage(
                "kafka.publish",
                event_id=str(row["event_id"]),
                topic=str(row["topic"]),
            ):
                failures: list[KafkaError | None] = []
                with health.operation("kafka"):
                    producer.produce(
                        str(row["topic"]),
                        key=str(row["partition_key"]).encode(),
                        value=cast(bytes, row["payload"]),
                        on_delivery=partial(record_delivery, target=failures),
                    )
                    if producer.flush(10) or failures != [None]:
                        raise RuntimeError("PMS_KAFKA_PUBLISH_FAILED")
                with health.operation():
                    repo.mark_published(
                        str(row["event_id"]), str(row["payload_digest"])
                    )


def run_localization_retry(repo: Repository) -> None:
    """Recheck unavailable languages on the owner schedule."""
    interval = int(required("AELEV_PMS_LOCALIZATION_RETRY_INTERVAL_SECONDS"))
    if not 60 <= interval <= 604800:
        raise RuntimeError("PMS_LOCALIZATION_RETRY_INTERVAL_INVALID")
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _sig, _frame: stopped.set())
    while not stopped.is_set():
        health.progress()
        with measured_stage("localization.retry"), health.operation():
            retried = repo.retry_outdated_unsupported_localizations()
        if retried:
            LOGGER.info(
                "unsupported_localizations_retried",
                extra={"outcome": "SUCCEEDED", "retry_count": retried},
            )
        health.wait(stopped, interval)


def provision_topics() -> None:
    """Create only PMS-owned topics; translator topics remain provider-owned."""
    admin = AdminClient(kafka_configuration("topic-provisioner", admin=True))
    partitions = int(required("AELEV_PMS_TOPIC_PARTITIONS"))
    replication = int(required("AELEV_PMS_TOPIC_REPLICATION_FACTOR"))
    configuration: dict[str, str] = {
        "cleanup.policy": "delete",
        "retention.ms": required("AELEV_PMS_TOPIC_RETENTION_MS"),
        "retention.bytes": required("AELEV_PMS_TOPIC_RETENTION_BYTES"),
        "max.message.bytes": required("AELEV_PMS_TOPIC_MAX_MESSAGE_BYTES"),
        "min.insync.replicas": required("AELEV_PMS_TOPIC_MIN_INSYNC_REPLICAS"),
    }
    names = (
        POLICY_PUBLISHED_TOPIC,
        LOCALIZATION_REQUEST_TOPIC,
        LOCALIZATION_RESULT_TOPIC,
    )
    metadata = admin.list_topics(timeout=15)
    missing = [
        NewTopic(
            name,
            num_partitions=partitions,
            replication_factor=replication,
            config=configuration,
        )
        for name in names
        if name not in metadata.topics
    ]
    if missing:
        for name, future in admin.create_topics(missing).items():
            future.result(timeout=30)
            LOGGER.info("PMS_TOPIC_CREATED:%s", name)
    metadata = admin.list_topics(timeout=15)
    for name in names:
        actual_partitions = metadata.topics[name].partitions
        if len(actual_partitions) != partitions or any(
            len(partition.replicas) != replication
            for partition in actual_partitions.values()
        ):
            raise RuntimeError(f"PMS_TOPIC_TOPOLOGY_MISMATCH:{name}")
    resources = [ConfigResource(ConfigResource.Type.TOPIC, name) for name in names]
    actual: dict[str, Any] = {
        resource.name: future.result(timeout=15)
        for resource, future in admin.describe_configs(resources).items()
    }
    for name in names:
        values = {key: entry.value for key, entry in actual[name].items()}
        mismatches = {
            key: (values.get(key), value)
            for key, value in configuration.items()
            if values.get(key) != value
        }
        if mismatches:
            raise RuntimeError(f"PMS_TOPIC_CONFIG_MISMATCH:{name}:{mismatches}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input")
    parser.add_argument("--actor", default="migration:operator")
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--languages", default="ru,zh,it")
    parser.add_argument(
        "role",
        choices=(
            "api",
            "migrate",
            "topic-provisioner",
            "localization-consumer",
            "translation-consumer",
            "localization-retry",
            "outbox",
            "import-policy",
            "verify-restored-state",
            "recover-evidence",
        ),
    )
    arguments = parser.parse_args()
    release()
    configure_logging(os.environ.get("AELEV_PMS_LOG_LEVEL", "INFO"))
    if arguments.role == "migrate":
        ensure_database_transport()
        command.upgrade(Config(required("AELEV_PMS_ALEMBIC_CONFIG")), "head")
        return
    telemetry_endpoint = os.environ.get("AELEV_PMS_OTLP_HTTP_ENDPOINT", "")
    telemetry_ca = os.environ.get("AELEV_PMS_TELEMETRY_CA_FILE", "")
    telemetry_cert = os.environ.get("AELEV_PMS_TELEMETRY_CLIENT_CERT_FILE", "")
    telemetry_key = os.environ.get("AELEV_PMS_TELEMETRY_CLIENT_KEY_FILE", "")
    validate_telemetry_credentials(
        telemetry_endpoint, telemetry_ca, telemetry_cert, telemetry_key
    )
    telemetry_provider = configure_telemetry(
        arguments.role,
        telemetry_endpoint,
        ca_file=telemetry_ca,
        client_cert_file=telemetry_cert,
        client_key_file=telemetry_key,
    )
    LOGGER.info(
        "pms_process_started",
        extra={"role": arguments.role, "outcome": "STARTED"},
    )
    if arguments.role == "topic-provisioner":
        provision_topics()
        return
    repo = repository()
    if arguments.role in HEALTH_ROLES:
        # This release's exact schema is required before any API or Kafka work.
        repo.ready()
        health.observe_engine(repo.engine)
    if arguments.role == "verify-restored-state":
        from policy_management.restore import verify_restored_state

        print(json.dumps(verify_restored_state(repo), sort_keys=True))
        return
    if arguments.role == "import-policy":
        if not arguments.input:
            parser.error("import-policy requires --input")
        from policy_management.migration import import_legacy_policy

        result = import_legacy_policy(
            repo,
            Path(arguments.input),
            actor=str(arguments.actor),
            activate=bool(arguments.activate),
        )
        print(json.dumps(result, sort_keys=True))
        return
    if arguments.role == "recover-evidence":
        if not arguments.input:
            parser.error("recover-evidence requires --input")
        from policy_management.evidence_recovery import recover_last_evidenced_policy

        result = recover_last_evidenced_policy(
            repo,
            Path(arguments.input),
            actor=str(arguments.actor),
            languages=tuple(
                language.strip().lower()
                for language in str(arguments.languages).split(",")
                if language.strip()
            ),
        )
        print(json.dumps(result, sort_keys=True))
        return
    if arguments.role == "api":
        ensure_oidc_transport()
        issuer = required("AELEV_PMS_OIDC_ISSUER")
        jwks_url = required("AELEV_PMS_OIDC_JWKS_URL")
        oidc_ca_file = (
            secure_file("AELEV_PMS_OIDC_CA_FILE")
            if urlsplit(jwks_url).scheme == "https"
            else None
        )
        app = create_app(
            repo,
            authenticator=OidcAuthenticator(
                issuer=issuer,
                audience=required("AELEV_PMS_OIDC_AUDIENCE"),
                jwks_url=jwks_url,
                ca_file=oidc_ca_file,
            ),
            oidc_issuer=issuer,
            oidc_client_id=required("AELEV_PMS_OIDC_CLIENT_ID"),
            allowed_origins=tuple(
                origin.strip()
                for origin in required("AELEV_PMS_UI_ORIGINS").split(",")
                if origin.strip()
            ),
            telemetry_provider=telemetry_provider,
        )
        certificate, key = api_tls_files()
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=8080,
            log_config=None,
            access_log=False,
            ssl_certfile=certificate,
            ssl_keyfile=key,
        )
        return
    if arguments.role == "localization-consumer":
        with health.monitor(arguments.role):
            run_localization_consumer(repo)
        return
    if arguments.role == "translation-consumer":
        with health.monitor(arguments.role):
            run_translation_consumer(repo)
        return
    if arguments.role == "localization-retry":
        with health.monitor(arguments.role):
            run_localization_retry(repo)
        return
    with health.monitor(arguments.role):
        run_outbox(repo)


def run_localization_consumer(repo: Repository) -> None:
    """Consume only the owner's current and legacy localization inputs."""
    run_consumer(
        repo,
        topic=(LOCALIZATION_REQUEST_TOPIC, LEGACY_LOCALIZATION_REQUEST_TOPIC),
        group=required("AELEV_PMS_LOCALIZATION_CONSUMER_GROUP"),
        event_name="PolicyLocalizationRequested",
        accept=lambda raw, topic, partition, offset: repo.accept_localization_request(
            raw, topic=topic, partition=partition, offset=offset
        ),
    )


def run_translation_consumer(repo: Repository) -> None:
    """Consume translation results without changing offsets or contracts."""
    run_consumer(
        repo,
        topic=TRANSLATION_RESULT_TOPIC,
        group=required("AELEV_PMS_TRANSLATION_CONSUMER_GROUP"),
        event_name="TranslationCompletedV2",
        accept=lambda raw, topic, partition, offset: repo.accept_translation_result(
            raw, topic=topic, partition=partition, offset=offset
        ),
    )


if __name__ == "__main__":
    main()
