from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
from collections.abc import Callable
from threading import Event
from urllib.parse import parse_qs, urlsplit

import uvicorn
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as StorageTimeoutError

from base_screening import health_heartbeat as health
from base_screening.api import create_api
from base_screening.auth import OidcAuthenticator
from base_screening.contract_artifact import verify_contract_artifact
from base_screening.egress import GatewayConnection
from base_screening.environment import getenv, require_setting
from base_screening.observability import (
    configure_logging,
    configure_telemetry,
    instrument_api,
    validate_telemetry_credentials,
)
from base_screening.parallel_workers import run_parallel_workers, validate_concurrency
from base_screening.repository import Repository
from base_screening.transport import DeltaConsumer, OutboxPublisher
from base_screening.triage import DomainTriager, GatewayFetcher, TriageWorker


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("api")
    commands.add_parser("delivery-worker")
    commands.add_parser("snapshot-recovery-worker")
    commands.add_parser("consumer")
    commands.add_parser("consume-once")
    commands.add_parser("triage-worker")
    triage_once = commands.add_parser("triage-once")
    triage_once.add_argument("--domain")
    commands.add_parser("policy-projection-consumer")
    commands.add_parser("topic-provisioner")
    commands.add_parser("outbox-publisher")
    commands.add_parser("publish-once")
    arguments = parser.parse_args()
    try:
        if arguments.command in {"api", "triage-worker", "triage-once"}:
            _run(arguments)
            return
        with health.monitor(arguments.command):
            _run(arguments)
    except SQLAlchemyError as error:
        sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
        if (
            isinstance(sqlstate, str)
            and len(sqlstate) == 5
            and sqlstate.isascii()
            and sqlstate.isalnum()
            and sqlstate.upper() == sqlstate
        ):
            reason = "STORAGE_SQLSTATE_" + sqlstate
        elif _transient_storage_error(error):
            reason = _storage_retry_reason(error)
        else:
            reason = "STORAGE_PERMANENT_FAILURE"
        logging.getLogger(__name__).error(
            "base_screening_storage_failed",
            extra={
                "operation": arguments.command,
                "outcome": "FAILED",
                "reason_code": reason,
            },
        )
        # SQLAlchemy's string representation can include the entire statement
        # and parameters. A CLI failure must not print received content/keys.
        raise SystemExit(1) from None


def _run(arguments: argparse.Namespace) -> None:
    configure_logging(getenv("AELEV_BSS_LOG_LEVEL", "INFO"))
    verify_contract_artifact()
    telemetry_endpoint = getenv("AELEV_BSS_OTLP_HTTP_ENDPOINT", "")
    telemetry_ca = getenv("AELEV_BSS_TELEMETRY_CA_FILE", "")
    telemetry_cert = getenv("AELEV_BSS_TELEMETRY_CLIENT_CERT_FILE", "")
    telemetry_key = getenv("AELEV_BSS_TELEMETRY_CLIENT_KEY_FILE", "")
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
    logging.getLogger(__name__).info(
        "base_screening_process_started",
        extra={"operation": arguments.command, "outcome": "STARTED"},
    )
    if arguments.command == "topic-provisioner":
        from base_screening.kafka_topics import provision_owned_topics

        provision_owned_topics(
            _kafka_configuration("base-screening-topic-provisioner", admin=True),
            partitions=int(_required("AELEV_BSS_TOPIC_PARTITIONS")),
            replication_factor=int(_required("AELEV_BSS_TOPIC_REPLICATION_FACTOR")),
            max_message_bytes=int(_required("AELEV_BSS_TOPIC_MAX_MESSAGE_BYTES")),
            min_insync_replicas=int(_required("AELEV_BSS_TOPIC_MIN_INSYNC_REPLICAS")),
        )
        return
    database_url = _required("AELEV_BSS_DATABASE_URL")
    _validate_database_transport(database_url)
    concurrency = (
        validate_concurrency(int(getenv("AELEV_BSS_TRIAGE_CONCURRENCY", "1")))
        if arguments.command == "triage-worker"
        else 1
    )
    repository = Repository(
        database_url,
        handoff_enabled=getenv("AELEV_BSS_HANDOFF_ENABLED", "false").lower() == "true",
        concurrent_workers=concurrency,
        background_readers=2 if arguments.command == "api" else 0,
        triage_zone_scope=getenv("AELEV_BSS_TRIAGE_ZONE_SCOPE", "")
        .strip()
        .lower()
        .lstrip(".")
        or None,
        policy_management_required=True,
    )
    if arguments.command not in {
        "outbox-publisher",
        "publish-once",
        "consumer",
        "consume-once",
    }:
        repository.verify_schema()
    if arguments.command == "policy-projection-consumer":
        from base_screening.policy_projection_runtime import (
            consume_policy_projections,
        )

        consume_policy_projections(
            repository, _kafka_configuration("base-screening-policy-projection")
        )
        return
    if arguments.command == "snapshot-recovery-worker":
        from base_screening.zone_snapshot import SnapshotReceiver

        receiver = SnapshotReceiver(repository)
        stopped = Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda _signal, _frame: stopped.set())
        try:
            while not stopped.is_set():
                try:
                    health.progress()
                    with health.operation():
                        done = repository.processes.run(
                            "snapshot-recovery", receiver.work_once
                        )
                    if not done:
                        stopped.wait(1)
                except SQLAlchemyError:
                    logging.getLogger(__name__).warning("snapshot_storage_retry")
                    stopped.wait(5)
        finally:
            repository.close()
        return
    if arguments.command == "delivery-worker":
        from base_screening.delivery import run

        run(repository)
        return
    if arguments.command == "api":
        api = _api(repository)
        instrument_api(api, telemetry_provider)
        uvicorn.run(
            api,
            host="0.0.0.0",
            port=8080,
            log_config=None,
            access_log=False,
        )
        return
    if arguments.command in {"triage-worker", "triage-once"}:
        if arguments.command == "triage-worker" and concurrency > 1:
            prefix = getenv("AELEV_BSS_WORKER_ID") or socket.gethostname()

            def run_slot(slot: int, stop: Event) -> None:
                worker_id = f"{prefix}:{os.getpid()}:triage-{slot}"
                with health.monitor("triage-worker", slot=slot):
                    _run_research_worker(
                        _triage_worker(repository, worker_id=worker_id),
                        repository=repository,
                        role="triage",
                        run_once=False,
                        worker_id=worker_id,
                        stop=stop,
                    )

            try:
                run_parallel_workers(run_slot, concurrency=concurrency)
            finally:
                repository.close()
            return
        worker = _triage_worker(
            repository,
            domain_name_scope=(
                arguments.domain.lower().rstrip(".")
                if arguments.command == "triage-once" and arguments.domain
                else None
            ),
        )
        with health.monitor("triage-worker"):
            _run_research_worker(
                worker,
                repository=repository,
                role="triage",
                run_once=arguments.command == "triage-once",
            )
        return
    if arguments.command in {"outbox-publisher", "publish-once"}:
        publisher = OutboxPublisher(_kafka_configuration("base-screening-outbox"))
        try:
            _run_outbox_publisher(
                publisher,
                repository=repository,
                run_once=arguments.command == "publish-once",
            )
        finally:
            repository.close()
        return
    configuration = _kafka_configuration("base-screening-domain-delta")
    group_id = getenv("AELEV_BSS_KAFKA_GROUP_ID", "aelev-web-discovery-crawler-v1")
    try:
        _run_delta_consumer(
            lambda: DeltaConsumer(configuration, group_id),
            repository=repository,
            run_once=arguments.command == "consume-once",
        )
    finally:
        repository.close()


def _transient_storage_error(error: SQLAlchemyError) -> bool:
    """Retry only connection, contention, resource and cancellation failures."""
    if isinstance(error, StorageTimeoutError):
        return True
    if not isinstance(error, OperationalError | InterfaceError):
        return False
    sqlstate = getattr(error.orig, "sqlstate", None)
    if sqlstate is None:
        return True
    return isinstance(sqlstate, str) and (
        sqlstate.startswith(("08", "53"))
        or sqlstate in {"40001", "40P01", "57014", "57P01", "57P02", "57P03"}
    )


def _storage_retry_reason(error: SQLAlchemyError) -> str:
    if isinstance(error, StorageTimeoutError):
        return "STORAGE_POOL_TIMEOUT"
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", "") or ""
    if sqlstate == "57014":
        return "STORAGE_STATEMENT_TIMEOUT"
    if sqlstate.startswith("53"):
        return "STORAGE_RESOURCE_UNAVAILABLE"
    if sqlstate.startswith("40"):
        return "STORAGE_TRANSACTION_CONFLICT"
    if sqlstate.startswith("57P"):
        return "STORAGE_SERVER_RESTARTING"
    return "STORAGE_CONNECTION_FAILURE"


def _run_delta_consumer(
    consumer_factory: Callable[[], DeltaConsumer],
    *,
    repository: Repository,
    run_once: bool,
    stop: Event | None = None,
) -> None:
    """Retry storage failures from committed Kafka offsets, never the next poll."""
    retry_delays = (1.0, 2.0, 5.0, 10.0, 30.0)
    failures = 0
    schema_verified = False
    consumer: DeltaConsumer | None = None
    if stop is None:
        stop = Event()
        if not run_once:
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda _signal, _frame: stop.set())
    poll_seconds = float(getenv("AELEV_BSS_POLL_SECONDS", "1"))

    def consume() -> bool:
        nonlocal consumer
        if consumer is None:
            consumer = consumer_factory()
        return consumer.run_once(repository, 10.0 if run_once else poll_seconds)

    def close_session() -> None:
        nonlocal consumer
        if consumer is not None:
            closing, consumer = consumer, None
            # enable.auto.commit is false: close cannot acknowledge a record
            # whose SQL write failed. A fresh session replays committed offsets.
            with health.operation("kafka"):
                closing.close()

    try:
        if not 0 < poll_seconds <= 60:
            raise ValueError("poll interval must be between 0 and 60 seconds")
        while not stop.is_set():
            try:
                health.progress()
                if not schema_verified:
                    repository.verify_schema()
                    schema_verified = True
                with health.operation():
                    done = repository.processes.run("delta-consumer", consume)
            except SQLAlchemyError as error:
                if run_once or not _transient_storage_error(error):
                    raise
                exhausted = failures == len(retry_delays)
                logging.getLogger(__name__).warning(
                    "delta_consumer_storage_retry_exhausted"
                    if exhausted
                    else "delta_consumer_storage_retry",
                    extra={
                        "operation": "delta-consumer",
                        "outcome": "FAILED" if exhausted else "RETRY",
                        "reason_code": _storage_retry_reason(error),
                        "attempt_count": failures + 1,
                        "retry_seconds": 0 if exhausted else retry_delays[failures],
                    },
                )
                if exhausted:
                    raise
                # Poll already advanced the client's in-memory position. Do
                # not poll it again after a failed transaction, even when the
                # control read failed before reaching the callback this time.
                close_session()
                stop.wait(retry_delays[failures])
                failures += 1
                continue
            if failures:
                logging.getLogger(__name__).info(
                    "delta_consumer_storage_recovered",
                    extra={"operation": "delta-consumer", "outcome": "RECOVERED"},
                )
            failures = 0
            if run_once:
                return
            if not done:
                stop.wait(min(poll_seconds, 1.0))
    finally:
        close_session()


def _run_outbox_publisher(
    publisher: OutboxPublisher,
    *,
    repository: Repository,
    run_once: bool,
    stop: Event | None = None,
) -> None:
    """Resume durable publication after bounded transient storage failures."""
    retry_delays = (1.0, 2.0, 5.0, 10.0, 30.0)
    failures = 0
    schema_verified = False
    if stop is None:
        stop = Event()
        if not run_once:
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda _signal, _frame: stop.set())
    try:
        poll_seconds = float(getenv("AELEV_BSS_POLL_SECONDS", "1"))
        if not 0 < poll_seconds <= 60:
            raise ValueError("poll interval must be between 0 and 60 seconds")
        while not stop.is_set():
            try:
                health.progress()
                if not schema_verified:
                    repository.verify_schema()
                    schema_verified = True
                with health.operation():
                    published = repository.processes.run(
                        "outbox", lambda: publisher.run_once(repository)
                    )
            except SQLAlchemyError as error:
                if run_once or not _transient_storage_error(error):
                    raise
                exhausted = failures == len(retry_delays)
                logging.getLogger(__name__).warning(
                    "outbox_storage_retry_exhausted"
                    if exhausted
                    else "outbox_storage_retry",
                    extra={
                        "operation": "outbox",
                        "outcome": "FAILED" if exhausted else "RETRY",
                        "reason_code": _storage_retry_reason(error),
                        "attempt_count": failures + 1,
                        "retry_seconds": 0 if exhausted else retry_delays[failures],
                    },
                )
                if exhausted:
                    raise
                stop.wait(retry_delays[failures])
                failures += 1
                continue
            if failures:
                logging.getLogger(__name__).info(
                    "outbox_storage_recovered",
                    extra={"operation": "outbox", "outcome": "RECOVERED"},
                )
            failures = 0
            if run_once:
                return
            if not published:
                stop.wait(poll_seconds)
    finally:
        publisher.close()


def _run_research_worker(
    worker: TriageWorker,
    *,
    repository: Repository,
    role: str,
    run_once: bool,
    worker_id: str | None = None,
    stop: Event | None = None,
) -> None:
    poll_seconds = float(getenv("AELEV_BSS_POLL_SECONDS", "1"))
    if not 0 < poll_seconds <= 60:
        raise ValueError("poll interval must be between 0 and 60 seconds")
    stop = stop or Event()
    try:
        while not stop.is_set():
            try:
                health.progress()
                with health.operation():
                    processed = repository.processes.run(
                        role, worker.run_once, worker_id=worker_id
                    )
            except (OperationalError, InterfaceError, StorageTimeoutError) as error:
                if run_once:
                    raise
                logging.getLogger(__name__).warning(
                    "screening_storage_unavailable",
                    extra={
                        "operation": role,
                        "outcome": "RETRY",
                        "reason_code": type(error).__name__,
                    },
                )
                stop.wait(max(5.0, poll_seconds))
                continue
            if run_once:
                return
            if not processed:
                stop.wait(min(poll_seconds, 1.0))
    finally:
        worker.close()


def _triage_worker(
    repository: Repository,
    *,
    domain_name_scope: str | None = None,
    worker_id: str | None = None,
    frontier_id_scope: str | None = None,
    batch_request_id: str | None = None,
) -> TriageWorker:
    timeout = float(getenv("AELEV_BSS_TIMEOUT_SECONDS", "7"))
    gateway = GatewayConnection.from_env(timeout_seconds=timeout)
    fetcher = GatewayFetcher(
        gateway,
        timeout_seconds=timeout,
        max_bytes=int(getenv("AELEV_BSS_FRONTIER_TRIAGE_MAX_BYTES", "196608")),
        robots_max_bytes=int(getenv("AELEV_BSS_ROBOTS_MAX_BYTES", "1048576")),
        user_agent=getenv("AELEV_BSS_USER_AGENT", "AELEV-Base-Screening/1.0"),
        max_redirects=int(getenv("AELEV_BSS_MAX_REDIRECTS", "5")),
    )
    content_fallback_fetcher = GatewayFetcher(
        gateway,
        timeout_seconds=timeout,
        max_bytes=int(
            getenv("AELEV_BSS_FRONTIER_TRIAGE_FALLBACK_MAX_BYTES", "1048576")
        ),
        robots_max_bytes=int(getenv("AELEV_BSS_ROBOTS_MAX_BYTES", "1048576")),
        user_agent=getenv("AELEV_BSS_USER_AGENT", "AELEV-Base-Screening/1.0"),
        max_redirects=int(getenv("AELEV_BSS_MAX_REDIRECTS", "5")),
    )
    return TriageWorker(
        repository,
        DomainTriager(
            fetcher,
            repository.active_exploration_policy,
            repository.content_change_features,
            content_fallback_fetcher=content_fallback_fetcher,
            localization_provider=repository.localized_subject_profile,
        ),
        worker_id=worker_id or getenv("AELEV_BSS_WORKER_ID") or socket.gethostname(),
        lease_seconds=int(getenv("AELEV_BSS_LEASE_SECONDS", "120")),
        max_attempts=int(getenv("AELEV_BSS_MAX_ATTEMPTS", "3")),
        retry_seconds=int(getenv("AELEV_BSS_RETRY_SECONDS", "300")),
        recheck_seconds=int(getenv("AELEV_BSS_FRONTIER_RECHECK_SECONDS", "604800")),
        domain_name_scope=domain_name_scope,
        frontier_id_scope=frontier_id_scope,
        batch_request_id=batch_request_id,
        technical_recheck_seconds=int(
            getenv("AELEV_BSS_TECHNICAL_RECHECK_SECONDS", "31536000")
        ),
    )


def _api(repository: Repository):
    issuer = getenv("AELEV_BSS_OIDC_ISSUER", "")
    jwks = getenv("AELEV_BSS_OIDC_JWKS_URL", "")
    audience = getenv("AELEV_BSS_OIDC_AUDIENCE", "base-screening")
    allowed_origins = tuple(
        value.strip()
        for value in getenv("AELEV_BSS_OPERATOR_UI_ORIGINS", "").split(",")
        if value.strip()
    )
    _validate_api_identity(issuer, jwks, audience, allowed_origins)
    authenticator = (
        OidcAuthenticator(
            issuer=issuer,
            audience=audience,
            jwks_url=jwks,
        )
        if issuer and jwks
        else None
    )
    return create_api(
        repository,
        authenticator=authenticator,
        oidc_issuer=issuer or "http://127.0.0.1:18080/realms/aelev",
        oidc_client_id=getenv("AELEV_BSS_OIDC_CLIENT_ID", "base-screening-swagger"),
        allowed_origins=allowed_origins,
    )


def _required(name: str) -> str:
    return require_setting(name)


def _environment() -> str:
    return getenv("AELEV_BSS_ENVIRONMENT", "production").strip().lower()


def _validate_database_transport(database_url: str) -> None:
    if _environment() == "local":
        return
    ssl_modes = parse_qs(urlsplit(database_url).query).get("sslmode", [])
    if ssl_modes not in (["require"], ["verify-ca"], ["verify-full"]):
        raise RuntimeError(
            "AELEV_BSS_DATABASE_URL must use sslmode=require, verify-ca, or "
            "verify-full outside local"
        )


def _kafka_configuration(client_id: str, *, admin: bool = False) -> dict[str, object]:
    configuration: dict[str, object] = {
        "bootstrap.servers": _required("AELEV_BSS_KAFKA_BOOTSTRAP_SERVERS"),
        "client.id": client_id,
    }
    protocol = getenv("AELEV_BSS_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT").upper()
    if _environment() != "local" and protocol != "SSL":
        raise RuntimeError(
            "Kafka mTLS with security protocol SSL is required outside local"
        )
    if protocol == "SSL":
        credential_prefix = "AELEV_BSS_KAFKA_ADMIN_" if admin else "AELEV_BSS_KAFKA_"
        configuration.update(
            {
                "security.protocol": "SSL",
                "ssl.ca.location": _required(credential_prefix + "CA_PATH"),
                "ssl.certificate.location": _required(
                    credential_prefix + "CLIENT_CERT_PATH"
                ),
                "ssl.key.location": _required(credential_prefix + "CLIENT_KEY_PATH"),
            }
        )
    elif protocol != "PLAINTEXT":
        raise RuntimeError("AELEV_BSS_KAFKA_SECURITY_PROTOCOL must be PLAINTEXT or SSL")
    return configuration


def _validate_api_identity(
    issuer: str,
    jwks_url: str,
    audience: str,
    allowed_origins: tuple[str, ...],
) -> None:
    if _environment() == "local":
        return
    if urlsplit(issuer).scheme != "https" or urlsplit(jwks_url).scheme != "https":
        raise RuntimeError("production API requires HTTPS OIDC issuer and JWKS URL")
    if audience != "base-screening":
        raise RuntimeError("production API requires its exact base-screening audience")
    if not allowed_origins or any(
        urlsplit(origin).scheme != "https" or "*" in origin
        for origin in allowed_origins
    ):
        raise RuntimeError("production API requires exact HTTPS operator UI origins")


if __name__ == "__main__":
    main()
