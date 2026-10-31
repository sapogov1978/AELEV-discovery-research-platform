"""Real PostgreSQL outage/recovery inside one isolated restore-helper container."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from advance_screening import health_signal
from advance_screening.repository import HEAD, Repository
from alembic import command
from alembic.config import Config


def execute(arguments: list[str]) -> None:
    answer = subprocess.run(arguments, capture_output=True, check=False, timeout=60)
    if answer.returncode:
        raise RuntimeError("ISOLATED_POSTGRESQL_COMMAND_FAILED")


def snapshot(repository: Repository) -> dict[str, Any]:
    with repository.engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        connection.execute(text("SET LOCAL statement_timeout='2s'"))
        controls = [
            list(row)
            for row in connection.execute(
                text(
                    "SELECT role,desired_state,revision FROM process_control "
                    "ORDER BY role"
                )
            )
        ]
        sentinel = connection.execute(
            text("SELECT value FROM retry_proof")
        ).scalar_one()
        jobs = connection.execute(text("SELECT count(*) FROM stage_job")).scalar_one()
        decisions = connection.execute(
            text("SELECT count(*) FROM stage_operator_decision")
        ).scalar_one()
    return {
        "control": controls,
        "jobs": jobs,
        "decisions": decisions,
        "sentinel_sha256": hashlib.sha256(sentinel.encode()).hexdigest(),
    }


def wait_healthy(process: subprocess.Popen[bytes], *, seconds: float = 5) -> None:
    deadline = time.monotonic() + 60
    since = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ValueError("ISOLATED_WORKER_EXITED")
        now = time.monotonic()
        if health_signal.healthy():
            since = since or now
            if now - since >= seconds:
                return
        else:
            since = None
        time.sleep(0.2)
    raise ValueError("ISOLATED_WORKER_HEALTH_DEADLINE")


def wait_presence(
    repository: Repository, process: subprocess.Popen[bytes], after: str = ""
) -> str:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ValueError("ISOLATED_WORKER_EXITED")
        try:
            with repository.engine.connect() as connection:
                row = connection.execute(
                    text(
                        "SELECT heartbeat_at::text FROM stage_runtime_status "
                        "WHERE role='worker' AND heartbeat_at>now()-interval "
                        "'10 seconds' ORDER BY heartbeat_at DESC LIMIT 1"
                    )
                ).scalar_one_or_none()
            if row and str(row) > after:
                return str(row)
        except DBAPIError:
            repository.engine.dispose()
        time.sleep(0.2)
    raise ValueError("ISOLATED_WORKER_PRESENCE_DEADLINE")


def prove(root: Path) -> dict[str, Any]:
    data, socket, pglog, output = (
        root / name for name in ("data", "socket", "postgresql.log", "worker.log")
    )
    socket.mkdir()
    execute(
        [
            "initdb",
            "-D",
            str(data),
            "--auth-local=trust",
            "--auth-host=reject",
            "--no-instructions",
        ]
    )
    options = (
        f"-c listen_addresses='' -c unix_socket_directories='{socket}' "
        "-c shared_buffers=32MB -c max_connections=12"
    )

    def start() -> None:
        execute(
            ["pg_ctl", "-D", str(data), "-l", str(pglog), "-o", options, "-w", "start"]
        )

    def stop() -> None:
        execute(["pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop"])

    # Private Unix socket fixture only; no TCP listener or TLS claim is made.
    url = f"postgresql+psycopg://aelev@/postgres?host={socket}&sslmode=verify-full&connect_timeout=2&target_session_attrs=read-write"
    repository = Repository(url, mode="SERVICE")
    worker: subprocess.Popen[bytes] | None = None
    environment = dict(
        os.environ,
        AELEV_ASC_MODE="SERVICE",
        AELEV_ASC_DATABASE_URL=url,
        AELEV_ASC_HEALTH_ROLE="worker",
        AELEV_ASC_OTLP_HTTP_ENDPOINT="",
    )
    environment.pop("AELEV_ASC_DATABASE_URL_FILE", None)
    os.environ["AELEV_ASC_HEALTH_ROLE"] = "worker"
    active = False
    try:
        start()
        active = True
        configuration = Config()
        configuration.set_main_option("script_location", "/opt/aelev/alembic")
        with repository.engine.begin() as connection:
            configuration.attributes["connection"] = connection
            command.upgrade(configuration, "head")
        repository.verify_schema()
        with repository.engine.begin() as connection:
            connection.execute(text("CREATE TABLE retry_proof(value text NOT NULL)"))
            connection.execute(
                text("INSERT INTO retry_proof VALUES ('retained-fixture')")
            )
        before = snapshot(repository)
        assert all(row[1] == "PAUSED" for row in before["control"])
        repository.engine.dispose()
        stop()
        active = False
        with output.open("wb") as log:
            worker = subprocess.Popen(
                [sys.executable, "-m", "advance_screening.runtime", "worker"],
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            identity = worker.pid
            wait_healthy(worker)
            start()
            active = True
            first = wait_presence(repository, worker)
            assert snapshot(repository) == before
            repository.engine.dispose()
            stop()
            active = False
            wait_healthy(worker)
            start()
            active = True
            second = wait_presence(repository, worker, first)
            assert second > first and worker.pid == identity
            assert snapshot(repository) == before
            repository.engine.dispose()
            stop()
            active = False
            wait_healthy(worker)
            worker.send_signal(signal.SIGTERM)
            assert worker.wait(timeout=20) == 0
            assert not health_signal.healthy()
            worker = None
            start()
            active = True
            assert snapshot(repository) == before
            # A distinct process still refuses an incompatible exact schema.
            with repository.engine.begin() as connection:
                connection.execute(
                    text("UPDATE alembic_version SET version_num='incompatible-proof'")
                )
            worker = subprocess.Popen(
                [sys.executable, "-m", "advance_screening.runtime", "worker"],
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            assert worker.wait(timeout=30) != 0
            assert not health_signal.healthy()
            worker = None
            with repository.engine.begin() as connection:
                connection.execute(
                    text("UPDATE alembic_version SET version_num=:head"), {"head": HEAD}
                )
            assert snapshot(repository) == before
        logs = output.read_text()
        assert "advance_screening_database_wait" in logs
        assert "advance_screening_database_recovered" in logs
        assert "ASC_SCHEMA_NOT_READY" in logs
        assert url not in logs
        return {
            "head": HEAD,
            "same_worker_pid": identity,
            "startup_outage_recovered": True,
            "running_outage_recovered": True,
            "shutdown_with_database_down": True,
            "wrong_head_rejected": True,
            "fixture_state_unchanged": before,
            "network": "none",
            "transport": "private-unix-socket",
        }
    finally:
        if worker is not None and worker.poll() is None:
            worker.terminate()
            worker.wait(timeout=20)
        repository.close()
        if active:
            stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="asc-database-retry-") as directory:
        print(json.dumps(prove(Path(directory)), sort_keys=True))
