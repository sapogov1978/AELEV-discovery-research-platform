# pyright: reportPrivateUsage=false
"""Runtime entry points for API, worker, and controlled real-file bootstrap."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import uvicorn
from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy import create_engine
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as StorageTimeoutError

from . import health_heartbeat as health
from .api import create_api
from .artifacts import LocalArtifactStore, S3ArtifactStore
from .auth import OidcAuthenticator
from .catalog import CzdsClient, IanaClient, credentials_from_json
from .contract_artifact import verify_contract_artifact
from .egress import GatewayConnection, GatewayTransport
from .kafka_topics import OWNED_TOPICS, KafkaTopicInspector
from .observability import (
    configure_logging,
    configure_telemetry,
    instrument_api,
    measured_stage,
    validate_telemetry_credentials,
)
from .operator_network import api_tls_files
from .outbox import OutboxPublisher
from .repository import ZoneRepository
from .service import ZoneIngestionService
from .zone_worker import run_zone_worker

LOGGER = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("api")
    subcommands.add_parser("worker")
    subcommands.add_parser("publisher")
    subcommands.add_parser("temporary-zone-consumer")
    subcommands.add_parser("topic-provisioner")
    snapshot = subcommands.add_parser("export-snapshot")
    snapshot.add_argument("--zone", required=True)
    snapshot.add_argument("--batch-size", type=int, default=1000)
    snapshot.add_argument("--max-batches", type=int)
    subcommands.add_parser("sync-iana")
    grant = subcommands.add_parser("put-grant")
    grant.add_argument("--zone", required=True)
    grant.add_argument("--expires-at", required=True)
    grant.add_argument("--minimum-interval-seconds", type=int, default=86_400)
    subcommands.add_parser("publish-outbox")
    subcommands.add_parser("verify-restored-state")
    retention = subcommands.add_parser("apply-retention")
    retention.add_argument("--outbox-retention-seconds", type=int)
    delta = subcommands.add_parser("resume-delta")
    delta.add_argument("--revision-id", required=True)
    bootstrap = subcommands.add_parser("ingest-existing-czds-file")
    bootstrap.add_argument("--zone", required=True)
    bootstrap.add_argument("--path", type=Path, required=True)
    bootstrap.add_argument("--provider-revision", required=True)
    bootstrap.add_argument("--acquired-at", required=True)
    arguments = parser.parse_args()

    configure_logging(os.getenv("AELEV_ZIS_LOG_LEVEL", "INFO"))
    verify_contract_artifact()
    telemetry_endpoint = os.getenv("AELEV_ZIS_OTLP_HTTP_ENDPOINT", "")
    telemetry_ca = os.getenv("AELEV_ZIS_TELEMETRY_CA_FILE", "")
    telemetry_cert = os.getenv("AELEV_ZIS_TELEMETRY_CLIENT_CERT_FILE", "")
    telemetry_key = os.getenv("AELEV_ZIS_TELEMETRY_CLIENT_KEY_FILE", "")
    validate_telemetry_credentials(
        telemetry_endpoint, telemetry_ca, telemetry_cert, telemetry_key
    )
    telemetry_provider = configure_telemetry(
        arguments.command,
        telemetry_endpoint,
        ca_file=telemetry_ca,
        client_cert_file=telemetry_cert,
        client_key_file=telemetry_key,
    )
    LOGGER.info(
        "zone_ingestion_process_started",
        extra={"role": arguments.command, "outcome": "STARTED"},
    )

    if arguments.command == "topic-provisioner":
        _provision_topics()
        return

    repository = _repository()
    if arguments.command == "export-snapshot":
        from .snapshot_export import export

        result = export(
            repository,
            _service(repository),
            arguments.zone,
            batch_size=arguments.batch_size,
            max_batches=arguments.max_batches,
        )
        print(json.dumps(result))
        return
    if arguments.command == "api":
        certificate, key = api_tls_files()
        uvicorn.run(
            _api(repository, telemetry_provider),
            host="0.0.0.0",
            port=8080,
            log_config=None,
            ssl_certfile=certificate,
            ssl_keyfile=key,
        )
    elif arguments.command == "worker":
        _worker(repository, _service(repository))
    elif arguments.command == "publisher":
        _publisher(repository, _service(repository))
    elif arguments.command == "temporary-zone-consumer":
        _temporary_zone_consumer(repository, _service(repository))
    elif arguments.command == "sync-iana":
        count = _service(repository).sync_iana(
            IanaClient(transport=_gateway_transport())
        )
        LOGGER.info("IANA catalogue synchronized", extra={"zone_count": count})
    elif arguments.command == "put-grant":
        grant_id = repository.put_grant(
            zone_name=arguments.zone.lower().rstrip("."),
            expires_at=datetime.fromisoformat(arguments.expires_at),
            minimum_interval_seconds=arguments.minimum_interval_seconds,
        )
        LOGGER.info("CZDS grant stored", extra={"grant_id": grant_id})
    elif arguments.command == "publish-outbox":
        published = OutboxPublisher(repository, _kafka_producer()).publish_once(100)
        LOGGER.info("outbox publication completed", extra={"published": published})
    elif arguments.command == "verify-restored-state":
        from aelev_delivery.journal import DeliveryJournal

        DeliveryJournal(repository._engine, "zone-ingestion").verify_archive()
        verified = _service(repository).verify_restored_state()
        LOGGER.info(
            "restored zone state verified",
            extra={"canonical_artifacts": verified},
        )
    elif arguments.command == "apply-retention":
        retention_seconds = (
            arguments.outbox_retention_seconds
            if arguments.outbox_retention_seconds is not None
            else _outbox_payload_retention_seconds()
        )
        result = _service(repository).apply_retention(
            outbox_payload_retention_seconds=retention_seconds
        )
        LOGGER.info("zone storage retention applied", extra=result)
    elif arguments.command == "resume-delta":
        revision = _service(repository).resume_delta(arguments.revision_id)
        LOGGER.info(
            "zone delta generation completed",
            extra={"revision_id": revision.revision_id, "state": revision.state},
        )
    elif arguments.command == "ingest-existing-czds-file":
        _ingest_existing(
            repository,
            _service(repository),
            zone_name=arguments.zone,
            path=arguments.path,
            provider_revision=arguments.provider_revision,
            provider_acquired_at=datetime.fromisoformat(arguments.acquired_at),
        )


def _repository() -> ZoneRepository:
    database_url = _required_secret_file("AELEV_ZIS_DATABASE_URL")
    _validate_database_transport(database_url)
    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=12,
        pool_timeout=5,
        pool_recycle=300,
    )
    health.observe_engine(engine)
    return ZoneRepository(engine)


def _service(repository: ZoneRepository) -> ZoneIngestionService:
    artifact_mode = os.getenv("AELEV_ZIS_ARTIFACT_MODE", "local")
    if artifact_mode == "s3":
        endpoint_url = _required("AELEV_ZIS_S3_ENDPOINT")
        if _environment() != "local" and not endpoint_url.startswith("https://"):
            raise RuntimeError("AELEV_ZIS_S3_ENDPOINT must use HTTPS outside local")
        artifacts = S3ArtifactStore(
            endpoint_url=endpoint_url,
            bucket=_required("AELEV_ZIS_S3_BUCKET"),
            access_key=_required_secret_file("AELEV_ZIS_S3_ACCESS_KEY"),
            secret_key=_required_secret_file("AELEV_ZIS_S3_SECRET_KEY"),
        )
    elif artifact_mode == "local":
        artifacts = LocalArtifactStore(Path(_required("AELEV_ZIS_ARTIFACT_ROOT")))
    else:
        raise RuntimeError("AELEV_ZIS_ARTIFACT_MODE must be local or s3")
    work_root = Path(os.getenv("AELEV_ZIS_WORK_ROOT", "/var/lib/aelev/zone-ingestion"))
    service = ZoneIngestionService(
        repository,
        artifacts,
        work_root=work_root,
        batch_size=int(os.getenv("AELEV_ZIS_DELTA_BATCH_SIZE", "10000")),
        normalize_chunk_records=int(
            os.getenv("AELEV_ZIS_NORMALIZE_CHUNK_RECORDS", "500000")
        ),
    )
    return service


def _api(
    repository: ZoneRepository,
    telemetry_provider: TracerProvider | None = None,
) -> FastAPI:
    issuer = os.getenv("AELEV_ZIS_OIDC_ISSUER", "")
    audience = os.getenv("AELEV_ZIS_OIDC_AUDIENCE", "zone-ingestion")
    jwks = os.getenv("AELEV_ZIS_OIDC_JWKS_URL", "")
    if _environment() != "local" and (
        not issuer.startswith("https://") or not jwks.startswith("https://")
    ):
        raise RuntimeError("OIDC issuer and JWKS must use HTTPS outside local")
    authenticator = (
        OidcAuthenticator(issuer=issuer, audience=audience, jwks_url=jwks)
        if issuer and jwks
        else None
    )
    api = create_api(
        repository,
        topic_inspector=KafkaTopicInspector(_kafka_reader_configuration()),
        authenticator=authenticator,
        oidc_issuer=issuer or "http://127.0.0.1:18080/realms/aelev",
        oidc_client_id=os.getenv("AELEV_ZIS_OIDC_CLIENT_ID", "zone-ingestion-swagger"),
        allowed_origins=tuple(
            origin.strip()
            for origin in os.getenv("AELEV_ZIS_OPERATOR_UI_ORIGINS", "").split(",")
            if origin.strip()
        ),
    )
    instrument_api(api, telemetry_provider)
    return api


def _czds_client() -> CzdsClient:
    username, password = credentials_from_json(
        _required_secret_file("AELEV_ZIS_ICANN_CZDS_CREDENTIALS_JSON")
    )
    return CzdsClient(
        username=username,
        password=password,
        timeout_seconds=float(os.getenv("AELEV_ZIS_CZDS_TIMEOUT_SECONDS", "120")),
        metadata_limit=int(os.getenv("AELEV_ZIS_CZDS_METADATA_MAX_BYTES", "5000000")),
        zone_limit=int(os.getenv("AELEV_ZIS_CZDS_ZONE_MAX_BYTES", "8000000000")),
        transport=_gateway_transport(),
    )


def _worker(repository: ZoneRepository, service: ZoneIngestionService) -> None:
    workers = int(os.getenv("AELEV_ZIS_WORKERS", "4"))
    if not 1 <= workers <= 8:
        raise ValueError("AELEV_ZIS_WORKERS must be between 1 and 8")
    stop = threading.Event()

    async def pool() -> None:
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(health.event_loop("worker"))
                for slot in range(workers):
                    group.create_task(
                        run_zone_worker(
                            repository,
                            lambda: _service(repository),
                            _czds_client,
                            worker_id=f"{socket.gethostname()}:{slot}",
                            stop=stop,
                            health_slot=slot + 1,
                        )
                    )
                await asyncio.to_thread(_schedule_zones, repository, service, stop)
        finally:
            stop.set()

    asyncio.run(pool())


def _schedule_zones(
    repository: ZoneRepository, service: ZoneIngestionService, stop: threading.Event
) -> None:
    with health.monitor("worker", slot=health.local_health.slots("worker") - 1):
        _schedule_loop(repository, service, stop)


def _schedule_loop(
    repository: ZoneRepository, service: ZoneIngestionService, stop: threading.Event
) -> None:
    czds = _czds_client()
    iana = IanaClient(transport=_gateway_transport())
    poll = float(os.getenv("AELEV_ZIS_WORKER_POLL_SECONDS", "60"))
    if not 0 < poll <= 60:
        raise ValueError("zone scheduler poll must be between 0 and 60 seconds")
    failures = {"IANA_CATALOGUE_SYNC": 0, "CZDS_ACCESS_SYNC": 0}
    storage_failures = 0
    storage_delays = (1.0, 2.0, 5.0, 10.0, 30.0)
    while not stop.is_set():
        health.progress()
        now = datetime.now(UTC)
        try:
            _schedule_metadata(repository, service, czds, iana, failures, now)
            try:
                repository.enqueue_available_zones()
                repository.processes.run(
                    "retention",
                    lambda moment=now: service.expire_incomplete_downloads(moment),
                )
            except SQLAlchemyError:
                raise
            except Exception as error:
                LOGGER.warning(
                    "zone scheduling maintenance failed",
                    extra={"reason_code": type(error).__name__},
                )
        except SQLAlchemyError as error:
            if not _transient_scheduler_storage_error(error):
                raise RuntimeError("ZONE_SCHEDULER_STORAGE_REJECTED") from None
            if storage_failures == len(storage_delays):
                raise RuntimeError("ZONE_SCHEDULER_STORAGE_RETRIES_EXHAUSTED") from None
            delay = storage_delays[storage_failures]
            storage_failures += 1
            LOGGER.warning(
                "zone scheduler storage retry",
                extra={
                    "reason_code": type(error).__name__,
                    "retry_count": storage_failures,
                },
            )
            if stop.wait(delay):
                return
            continue
        else:
            storage_failures = 0
        stop.wait(poll)


def _transient_scheduler_storage_error(error: SQLAlchemyError) -> bool:
    if isinstance(error, StorageTimeoutError):
        return True
    if not isinstance(error, OperationalError | InterfaceError):
        return False
    sqlstate = getattr(error.orig, "sqlstate", None)
    return sqlstate is None or (
        isinstance(sqlstate, str)
        and (
            sqlstate.startswith(("08", "53"))
            or sqlstate in {"40001", "40P01", "57014", "57P01", "57P02", "57P03"}
        )
    )


def _schedule_metadata(
    repository: ZoneRepository,
    service: ZoneIngestionService,
    czds: CzdsClient,
    iana: IanaClient,
    failures: dict[str, int],
    now: datetime,
) -> None:
    """Reread durable deadlines after an uncertain SQL/control acknowledgement."""
    for kind, role, hour, minute in (
        ("IANA_CATALOGUE_SYNC", "iana-catalogue", 0, 15),
        ("CZDS_ACCESS_SYNC", "czds-access", 7, 0),
    ):
        with repository.processes.work(role) as allowed:
            if not allowed:
                continue
            due = repository.next_sync_scheduled_at(kind, default=now)
            if now < due:
                continue
            with health.operation():
                _sync_metadata(
                    repository,
                    service,
                    czds,
                    iana,
                    failures,
                    kind,
                    due,
                    now,
                    hour,
                    minute,
                )
            repository.processes.mark_completed(role)


def _sync_metadata(
    repository: ZoneRepository,
    service: ZoneIngestionService,
    czds: CzdsClient,
    iana: IanaClient,
    failures: dict[str, int],
    kind: str,
    due: datetime,
    now: datetime,
    hour: int,
    minute: int,
) -> datetime:
    run_id = repository.start_sync_run(kind, scheduled_for=due)
    try:
        with measured_stage("metadata.sync", kind=kind):
            if kind == "IANA_CATALOGUE_SYNC":
                count = service.sync_iana(iana)
            else:
                # No HEAD or download of an individual zone in this loop.
                catalogue = czds.catalogue()
                repository.reconcile_czds_grants(czds.grant_statuses())
                repository.record_czds_availability(
                    {entry.zone_name: entry.url for entry in catalogue}
                )
                count = len(catalogue)
    except Exception as error:
        failures[kind] += 1
        upcoming = now + timedelta(
            seconds=_retry_delay(
                failures[kind],
                base_seconds=float(
                    os.getenv("AELEV_ZIS_SYNC_RETRY_BASE_SECONDS", "300")
                ),
                maximum_seconds=float(
                    os.getenv("AELEV_ZIS_SYNC_RETRY_MAX_SECONDS", "3600")
                ),
            )
        )
        repository.finish_sync_run(
            run_id,
            state="FAILED",
            next_scheduled_at=upcoming,
            error_code=type(error).__name__,
        )
        LOGGER.warning(
            "zone metadata synchronization failed",
            extra={"kind": kind, "reason_code": type(error).__name__},
        )
    else:
        failures[kind] = 0
        upcoming = _next_daily_utc(now, hour=hour, minute=minute)
        repository.finish_sync_run(
            run_id,
            state="SUCCEEDED",
            next_scheduled_at=upcoming,
            result_count=count,
        )
    return upcoming


def _next_daily_utc(moment: datetime, *, hour: int, minute: int) -> datetime:
    if moment.tzinfo is None or not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("daily UTC schedule is invalid")
    candidate = moment.astimezone(UTC).replace(
        hour=hour,
        minute=minute,
        second=0,
        microsecond=0,
    )
    return candidate + timedelta(days=1) if candidate <= moment else candidate


def _next_czds_sync_after_run(
    moment: datetime, *, deferred_acquisitions: tuple[datetime, ...] = ()
) -> datetime:
    """Wake at the earliest allowed acquisition, including missed deadlines."""
    return min(
        (
            _next_daily_utc(moment, hour=7, minute=0),
            *(max(moment, deadline) for deadline in deferred_acquisitions),
        )
    )


def _retry_delay(
    failure_count: int, *, base_seconds: float, maximum_seconds: float
) -> float:
    if failure_count < 1 or base_seconds <= 0 or maximum_seconds < base_seconds:
        raise ValueError("zone sync retry policy is invalid")
    return min(maximum_seconds, base_seconds * (2 ** min(failure_count - 1, 10)))


def _publisher(repository: ZoneRepository, service: ZoneIngestionService) -> None:
    with health.monitor("publisher"):
        _publish_loop(repository, service)


def _publish_loop(repository: ZoneRepository, service: ZoneIngestionService) -> None:
    outbox = OutboxPublisher(repository, _kafka_producer())
    poll_seconds = float(os.getenv("AELEV_ZIS_OUTBOX_POLL_SECONDS", "1"))
    maintenance_seconds = float(
        os.getenv("AELEV_ZIS_STORAGE_MAINTENANCE_SECONDS", "300")
    )
    next_maintenance = 0.0
    while True:
        health.progress()
        try:
            with health.operation():
                published = repository.processes.run(
                    "zone-publication", lambda: outbox.publish_once(100)
                )
        except Exception:
            LOGGER.exception("zone outbox publication failed")
            time.sleep(poll_seconds)
            continue
        if time.monotonic() >= next_maintenance:
            try:
                result = repository.processes.run(
                    "retention",
                    lambda: service.apply_retention(
                        outbox_payload_retention_seconds=(
                            _outbox_payload_retention_seconds()
                        )
                    ),
                )
            except Exception:
                LOGGER.exception("zone storage retention failed")
            else:
                if result and any(result.values()):
                    LOGGER.info("zone storage retention applied", extra=result)
            next_maintenance = time.monotonic() + maintenance_seconds
        if not published:
            time.sleep(poll_seconds)


def _temporary_zone_consumer(
    repository: ZoneRepository, service: ZoneIngestionService
) -> None:
    with health.monitor("temporary-zone-consumer"):
        _temporary_zone_loop(repository, service)


def _temporary_zone_loop(
    repository: ZoneRepository, service: ZoneIngestionService
) -> None:
    from .temporary_zone_consumer import (
        TemporaryZoneFileConsumer,
        TemporaryZoneFileProcessor,
    )

    work_root = Path(os.getenv("AELEV_ZIS_WORK_ROOT", "/var/lib/aelev/zone-ingestion"))
    consumer = TemporaryZoneFileConsumer(
        _kafka_transport_configuration(
            client_id="zone-ingestion-temporary-zone-consumer",
            admin=False,
        ),
        os.getenv(
            "AELEV_ZIS_TEMPORARY_ZONE_GROUP_ID",
            "aelev-zone-ingestion-temporary-zone-v1",
        ),
        TemporaryZoneFileProcessor(
            repository,
            service,
            work_root=work_root,
        ),
        repository,
        max_event_bytes=int(
            os.getenv("AELEV_ZIS_TEMPORARY_ZONE_MAX_EVENT_BYTES", "8000000")
        ),
    )
    poll_seconds = float(os.getenv("AELEV_ZIS_TEMPORARY_ZONE_POLL_SECONDS", "1"))
    if not 0 < poll_seconds <= 60:
        raise ValueError(
            "temporary zone poll interval must be between 0 and 60 seconds"
        )
    try:
        while True:
            health.progress()
            with health.operation():
                processed = consumer.run_once(poll_seconds)
            if not processed:
                time.sleep(min(poll_seconds, 1.0))
    finally:
        consumer.close()


def _outbox_payload_retention_seconds() -> int:
    value = int(os.getenv("AELEV_ZIS_OUTBOX_PAYLOAD_RETENTION_SECONDS", "86400"))
    if value < 0:
        raise RuntimeError(
            "AELEV_ZIS_OUTBOX_PAYLOAD_RETENTION_SECONDS cannot be negative"
        )
    return value


def _ingest_existing(
    repository: ZoneRepository,
    service: ZoneIngestionService,
    *,
    zone_name: str,
    path: Path,
    provider_revision: str,
    provider_acquired_at: datetime,
) -> None:
    """Process bytes already obtained from CZDS; never fabricates domain data."""
    if not path.is_file():
        raise FileNotFoundError(path)
    revision = repository.schedule_revision(zone_name, provider_revision)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    with path.open("rb") as stream:
        gzip_encoded = stream.read(2) == b"\x1f\x8b"
    raw_digest = f"sha256:{digest.hexdigest()}"
    raw_size = path.stat().st_size
    if revision.state in {"COMMITTED", "DIFFING", "OUTBOX_READY", "PUBLISHED"}:
        repository.record_existing_acquisition(
            revision.revision_id,
            raw_digest=raw_digest,
            raw_size=raw_size,
            provider_acquired_at=provider_acquired_at,
        )
        LOGGER.info(
            "existing CZDS acquisition provenance updated",
            extra={"revision_id": revision.revision_id},
        )
        if revision.state in {"COMMITTED", "DIFFING"}:
            resumed = service.resume_delta(revision.revision_id)
            LOGGER.info(
                "existing CZDS delta generation resumed",
                extra={
                    "revision_id": resumed.revision_id,
                    "state": resumed.state,
                },
            )
        return
    result = service.process_existing_download(
        revision.revision_id,
        path,
        raw_digest=raw_digest,
        raw_size=raw_size,
        gzip_encoded=gzip_encoded,
        provider_acquired_at=provider_acquired_at,
    )
    LOGGER.info(
        "existing CZDS file processed",
        extra={
            "revision_id": result.revision_id,
            "zone_name": result.zone_name,
            "state": result.state,
            "delegation_count": result.delegation_count,
            "normalized_digest": result.normalized_digest,
            "completed_at": datetime.now(UTC).isoformat(),
        },
    )


def _gateway_transport() -> GatewayTransport:
    timeout_seconds = float(os.getenv("AELEV_ZIS_CZDS_TIMEOUT_SECONDS", "120"))
    return GatewayTransport(
        connection=GatewayConnection.from_env(timeout_seconds=timeout_seconds),
        max_response_bytes=int(
            os.getenv("AELEV_ZIS_CZDS_ZONE_MAX_BYTES", "8000000000")
        ),
    )


def _kafka_producer() -> Producer:
    return Producer(_kafka_configuration())


def _kafka_configuration() -> dict[str, object]:
    configuration: dict[str, object] = {
        **_kafka_transport_configuration(
            client_id="zone-ingestion-outbox", admin=False
        ),
        "enable.idempotence": True,
        "acks": "all",
        "message.max.bytes": 8_388_608,
        "compression.type": "zstd",
        "linger.ms": 20,
    }
    return configuration


def _kafka_reader_configuration() -> dict[str, object]:
    return _kafka_transport_configuration(
        client_id="zone-ingestion-topic-inspector",
        admin=False,
        identity="KAFKA_READER",
    )


def _kafka_transport_configuration(
    *, client_id: str, admin: bool, identity: str | None = None
) -> dict[str, object]:
    configuration: dict[str, object] = {
        "bootstrap.servers": _required("AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS"),
        "client.id": client_id,
    }
    protocol = os.getenv("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT").upper()
    if _environment() != "local" and protocol != "SSL":
        raise RuntimeError(
            "Kafka mTLS with security protocol SSL is required outside local"
        )
    if protocol == "SSL":
        identity = identity or ("KAFKA_ADMIN" if admin else "KAFKA")
        configuration.update(
            {
                "security.protocol": "SSL",
                "ssl.ca.location": _required(f"AELEV_ZIS_{identity}_CA_PATH"),
                "ssl.certificate.location": _required(
                    f"AELEV_ZIS_{identity}_CLIENT_CERT_PATH"
                ),
                "ssl.key.location": _required(f"AELEV_ZIS_{identity}_CLIENT_KEY_PATH"),
            }
        )
    elif protocol != "PLAINTEXT":
        raise RuntimeError("AELEV_ZIS_KAFKA_SECURITY_PROTOCOL must be PLAINTEXT or SSL")
    return configuration


def _provision_topics() -> None:
    """Create and verify the three topics owned by Zone Ingestion."""
    partitions = _required_positive_int("AELEV_ZIS_TOPIC_PARTITIONS")
    replication = _required_positive_int("AELEV_ZIS_TOPIC_REPLICATION_FACTOR")
    minimum_isr = _required_positive_int("AELEV_ZIS_TOPIC_MIN_INSYNC_REPLICAS")
    if minimum_isr > replication:
        raise RuntimeError(
            "AELEV_ZIS_TOPIC_MIN_INSYNC_REPLICAS cannot exceed replication factor"
        )
    configuration = {
        "cleanup.policy": "delete",
        "retention.ms": "-1",
        "retention.bytes": "-1",
        "max.message.bytes": str(
            _required_positive_int("AELEV_ZIS_TOPIC_MAX_MESSAGE_BYTES")
        ),
        "min.insync.replicas": str(minimum_isr),
    }
    admin = AdminClient(
        _kafka_transport_configuration(
            client_id="zone-ingestion-topic-provisioner", admin=True
        )
    )
    metadata = admin.list_topics(timeout=15)
    missing = [
        NewTopic(
            name,
            num_partitions=partitions,
            replication_factor=replication,
            config=configuration,
        )
        for name in OWNED_TOPICS
        if name not in metadata.topics
    ]
    for name, future in admin.create_topics(missing).items() if missing else ():
        future.result(timeout=30)
        LOGGER.info("Zone Ingestion topic created", extra={"topic": name})

    metadata = admin.list_topics(timeout=15)
    for name in OWNED_TOPICS:
        topic = metadata.topics.get(name)
        if topic is None or getattr(topic, "error", None) is not None:
            raise RuntimeError(f"ZIS_TOPIC_UNAVAILABLE:{name}")
        actual_partitions = topic.partitions
        if len(actual_partitions) != partitions or any(
            len(partition.replicas) != replication
            for partition in actual_partitions.values()
        ):
            raise RuntimeError(f"ZIS_TOPIC_TOPOLOGY_MISMATCH:{name}")

    resources = [
        ConfigResource(ConfigResource.Type.TOPIC, name) for name in OWNED_TOPICS
    ]
    actual = {
        resource.name: future.result(timeout=15)
        for resource, future in admin.describe_configs(resources).items()
    }
    for name in OWNED_TOPICS:
        values = {key: entry.value for key, entry in actual[name].items()}
        mismatches = {
            key: (values.get(key), value)
            for key, value in configuration.items()
            if values.get(key) != value
        }
        if mismatches:
            raise RuntimeError(f"ZIS_TOPIC_CONFIG_MISMATCH:{name}:{mismatches}")


def _required_positive_int(name: str) -> int:
    value = _required_integer(name, minimum=1)
    return int(value)


def _required_integer(name: str, *, minimum: int) -> str:
    raw = _required(name)
    try:
        value = int(raw)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return str(value)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    file_name = os.getenv(f"{name}_FILE", "").strip()
    if value and file_name:
        raise RuntimeError(f"set only one of {name} and {name}_FILE")
    if file_name:
        try:
            value = Path(file_name).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise RuntimeError(f"cannot read {name}_FILE") from error
    if not value:
        raise RuntimeError(f"{name} or {name}_FILE is required")
    return value


def _required_secret_file(name: str) -> str:
    if os.getenv(name, "").strip():
        raise RuntimeError(f"{name} must not be passed directly; use {name}_FILE")
    file_name = os.getenv(f"{name}_FILE", "").strip()
    if not file_name:
        raise RuntimeError(f"{name}_FILE is required")
    try:
        value = Path(file_name).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise RuntimeError(f"cannot read {name}_FILE") from error
    if not value:
        raise RuntimeError(f"{name}_FILE is empty")
    return value


def _environment() -> str:
    return os.getenv("AELEV_ZIS_ENVIRONMENT", "production").strip().lower()


def _validate_database_transport(database_url: str) -> None:
    if _environment() == "local":
        return
    ssl_modes = parse_qs(urlsplit(database_url).query).get("sslmode", [])
    if ssl_modes not in (["require"], ["verify-ca"], ["verify-full"]):
        raise RuntimeError(
            "AELEV_ZIS_DATABASE_URL must use sslmode=require, verify-ca, or "
            "verify-full outside local"
        )


if __name__ == "__main__":
    main()
