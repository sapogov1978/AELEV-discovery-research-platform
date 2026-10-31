"""Self-contained API, migrations and independently controlled queue roles."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .environment import database_url, getenv, require_setting

if TYPE_CHECKING:
    from .repository import Repository


def main() -> None:
    role = sys.argv[1] if len(sys.argv) == 2 else ""
    if role not in {
        "api",
        "migrate",
        "consumer",
        "worker",
        "trainer",
        "outbox",
        "durable-delivery",
        "activate-intake",
        "health",
    }:
        raise SystemExit("ASC_ROLE_INVALID")
    mode = getenv("AELEV_ASC_MODE", "PREVIEW")
    if mode not in {"PREVIEW", "SERVICE"}:
        raise SystemExit("ASC_MODE_INVALID")
    if mode == "PREVIEW" and role not in {"api", "migrate"}:
        raise SystemExit("ASC_PREVIEW_ACTIVE_ROLE_DISABLED")
    if role == "health":
        from .health import healthy

        raise SystemExit(0 if healthy() else 1)

    # The compatibility health command must not import the application either.
    import uvicorn

    from alembic import command
    from alembic.config import Config

    from .api import create_app
    from .auth import OidcAuthenticator
    from .contract_artifact import verify_contract_artifact
    from .observability import (
        configure_logging,
        configure_telemetry,
        instrument_api,
        validate_telemetry_credentials,
    )
    from .repository import Repository

    configure_logging(getenv("AELEV_ASC_LOG_LEVEL", "INFO"))
    verify_contract_artifact()
    repository = Repository(database_url(), mode=mode)
    if role == "migrate":
        configuration = Config()
        configuration.set_main_option(
            "script_location",
            str(Path(__file__).resolve().parents[2] / "alembic"),
        )
        with repository.engine.begin() as connection:
            configuration.attributes["connection"] = connection
            command.upgrade(configuration, "head")
        repository.verify_schema()
        repository.close()
        return
    from .database_retry import BACKGROUND_ROLES, wait_for_schema

    if role in BACKGROUND_ROLES:
        try:
            available = wait_for_schema(repository, role)
        except Exception:
            repository.close()
            raise
        if not available:
            repository.close()
            return
    else:
        repository.verify_schema()
    if role == "activate-intake":
        # Explicit deployment command, never an implicit startup/resume hook.
        for process in cast(
            list[dict[str, Any]], repository.processes.overview()["processes"]
        ):
            if process["role"] != "consumer" or process["desired_state"] == "RUNNING":
                continue
            repository.processes.command(
                process["role"],
                action="RESUME",
                actor_id="advance-screening-deployment",
                expected_revision=process["revision"],
                idempotency_key=f"activate-intake:{process['role']}:{process['revision']}",
                rationale="Enable independent intake; retain other process states",
            )
        repository.close()
        return
    endpoint = getenv("AELEV_ASC_OTLP_HTTP_ENDPOINT", "")
    ca = getenv("AELEV_ASC_TELEMETRY_CA_FILE", "")
    cert = getenv("AELEV_ASC_TELEMETRY_CLIENT_CERT_FILE", "")
    key = getenv("AELEV_ASC_TELEMETRY_CLIENT_KEY_FILE", "")
    validate_telemetry_credentials(endpoint, ca, cert, key)
    provider = configure_telemetry(
        role,
        endpoint,
        ca_file=ca,
        client_cert_file=cert,
        client_key_file=key,
    )
    if role != "api":
        try:
            run_role(repository, role)
        finally:
            repository.close()
        return
    issuer = require_setting("AELEV_ASC_OIDC_ISSUER")
    app = create_app(
        repository,
        OidcAuthenticator(
            issuer=issuer,
            audience=require_setting("AELEV_ASC_OIDC_AUDIENCE"),
            jwks_url=require_setting("AELEV_ASC_OIDC_JWKS_URL"),
            ca_file=require_setting("AELEV_ASC_OIDC_CA_FILE"),
        ),
        issuer=issuer,
        client_id=require_setting("AELEV_ASC_OIDC_CLIENT_ID"),
    )
    instrument_api(app, provider)
    logging.getLogger(__name__).info("advance_screening_api_started")
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8080,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=20,
    )


def kafka_configuration() -> dict[str, object]:
    protocol = require_setting("AELEV_ASC_KAFKA_SECURITY_PROTOCOL")
    if protocol not in {"PLAINTEXT", "SSL"}:
        raise RuntimeError("ASC_KAFKA_SECURITY_PROTOCOL_INVALID")
    if protocol == "PLAINTEXT" and getenv("AELEV_ASC_ENVIRONMENT") != "local":
        raise RuntimeError("ASC_KAFKA_TLS_REQUIRED")
    configuration: dict[str, object] = {
        "bootstrap.servers": require_setting("AELEV_ASC_KAFKA_BOOTSTRAP_SERVERS"),
        "security.protocol": protocol,
        "client.id": "advance-screening",
    }
    if protocol == "SSL":
        configuration.update(
            {
                "ssl.ca.location": require_setting("AELEV_ASC_KAFKA_CA_FILE"),
                "ssl.certificate.location": require_setting(
                    "AELEV_ASC_KAFKA_CLIENT_CERT_FILE"
                ),
                "ssl.key.location": require_setting("AELEV_ASC_KAFKA_CLIENT_KEY_FILE"),
                "ssl.endpoint.identification.algorithm": "https",
            }
        )
    return configuration


def run_role(repository: Repository, role: str) -> None:
    from aelev_delivery.journal import DeliveryJournal
    from aelev_delivery.runtime import DeliveryRuntime

    from .delivery import resolve_recipients
    from .queue import Queue
    from .transport import Intake, Outbox
    from .worker import Worker, run

    if role == "trainer":
        from .trainer import Trainer

        trainer = Trainer(repository, qwen_only=True)
        run(
            repository,
            role,
            trainer.once,
            controlled=False,
            worker_id=trainer.worker_id,
        )
        return
    if role == "worker":
        from .qwen import QwenScreener

        worker = Worker(
            repository,
            Path(getenv("AELEV_ASC_MODEL_FILE", "/run/model/release.json")),
            getenv("AELEV_ASC_MODEL_DIGEST", ""),
            loader=QwenScreener,
        )
        run(repository, role, worker.once, controlled=False, worker_id=worker.worker_id)
        return
    configuration = kafka_configuration()
    journal = DeliveryJournal(
        repository.engine, repository.owner, resolve_recipients=resolve_recipients
    )
    if role == "durable-delivery":

        def accept(topic: str, key: str, raw: bytes) -> None:
            with repository.processes.work("consumer") as allowed:
                if not allowed:
                    raise ValueError("ASC_INTAKE_PAUSED")
                Queue(repository.engine).accept(topic, key, raw)

        delivery = DeliveryRuntime(
            journal,
            configuration,
            accept,
            retry_seconds=int(getenv("AELEV_ASC_DELIVERY_RETRY_SECONDS", "300")),
        )
        try:
            run(repository, role, delivery.tick)
        finally:
            delivery.consumer.close()
            delivery.producer.flush(12)
        return
    adapter = (
        Intake(Queue(repository.engine), configuration)
        if role == "consumer"
        else Outbox(journal, configuration)
    )
    try:
        run(repository, role, adapter.once)
    finally:
        adapter.close()


if __name__ == "__main__":
    main()
