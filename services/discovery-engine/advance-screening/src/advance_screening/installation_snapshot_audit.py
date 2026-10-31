"""Read the frozen owner's full database without changing process commands."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from .database_backup_connection import connection
from .installation_files import atomic


def audit(source: Path, *, deadline: float) -> dict[str, Any]:
    # Imported on use: restore's archive reader uses Backup.file_proof, but the
    # existing whole-table fingerprint remains the single canonical algorithm.
    from .installation_restore import contents

    if time.monotonic() >= deadline:
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_DEADLINE")
    if any(
        key.startswith("PG") and key not in {"PG_MAJOR", "PG_VERSION", "PGDATA"}
        for key in os.environ
    ):
        raise ValueError("ASC_INSTALL_DATABASE_INHERITED_OPTIONS_FORBIDDEN")
    environment, pgpass = connection(source)
    arguments: dict[str, Any] = {
        key: environment[value]
        for key, value in {
            "host": "PGHOST",
            "port": "PGPORT",
            "user": "PGUSER",
            "dbname": "PGDATABASE",
            "sslmode": "PGSSLMODE",
            "target_session_attrs": "PGTARGETSESSIONATTRS",
        }.items()
    }
    arguments["connect_timeout"] = max(
        1, min(int(environment["PGCONNECT_TIMEOUT"]), 10)
    )
    for key, value in {
        "sslrootcert": "PGSSLROOTCERT",
        "sslcert": "PGSSLCERT",
        "sslkey": "PGSSLKEY",
    }.items():
        arguments[key] = str(source / Path(environment[value]).name)
    with tempfile.TemporaryDirectory(prefix="asc-source-audit-") as temporary:
        password = Path(temporary) / "pgpass"
        atomic(password, pgpass.encode())
        arguments["passfile"] = str(password)
        engine = create_engine(
            URL.create("postgresql+psycopg"),
            connect_args=arguments,
            hide_parameters=True,
            poolclass=NullPool,
        )
        try:
            with engine.connect() as active:
                active.execute(text("SET TRANSACTION READ ONLY"))
                active.execute(text("SET LOCAL statement_timeout='3s'"))
                if (
                    active.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname=current_database() "
                            "AND pid<>pg_backend_pid() "
                            "AND backend_type='client backend'"
                        )
                    ).scalar_one()
                    != 0
                ):
                    raise ValueError("ASC_INSTALL_DATABASE_WRITERS_NOT_QUIESCED")
            result = contents(engine, deadline=deadline, database="advance_screening")
            worker = [
                row for row in result["process_control"] if row["role"] == "worker"
            ]
            if len(worker) != 1 or worker[0]["desired_state"] != "PAUSED":
                raise ValueError("ASC_INSTALL_DATABASE_QUEUE_NOT_PAUSED")
            return result
        finally:
            engine.dispose()
