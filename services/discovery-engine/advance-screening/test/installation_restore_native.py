"""Opt-in real PostgreSQL read check inside the isolated restore-helper image."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError

from advance_screening.installation_restore import (
    BIN,
    DATABASE,
    HEAD,
    ROW_BATCH,
    contents,
)
from advance_screening.repository import ROLES


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-only", action="store_true")
    arguments = parser.parse_args()
    os.umask(0o077)
    if os.getuid() != 10001:
        raise ValueError("run only as the restore-helper's unprivileged owner")
    environment = {"PATH": str(BIN) + ":/usr/bin:/bin", "LANG": "C", "TZ": "UTC"}

    def run(tool: str, *arguments: str) -> bytes:
        result = subprocess.run(
            [str(BIN / tool), *arguments],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=45,
        )
        return result.stdout

    with tempfile.TemporaryDirectory(prefix="asc-restore-native-") as temporary:
        root = Path(temporary)
        data, socket = root / "data", root / "socket"
        socket.mkdir(mode=0o700)
        run(
            "initdb",
            "-D",
            str(data),
            "--auth-local=trust",
            "--auth-host=reject",
            "--no-locale",
            "--encoding=UTF8",
            "--username=" + DATABASE,
        )
        try:
            options = shlex.join(
                [
                    "-c",
                    "listen_addresses=",
                    "-c",
                    "unix_socket_directories=" + str(socket),
                    "-c",
                    "shared_buffers=16MB",
                    "-c",
                    "max_connections=5",
                    "-c",
                    "work_mem=64kB",
                    "-c",
                    "temp_file_limit=1024",
                ]
            )
            run(
                "pg_ctl",
                "-D",
                str(data),
                "-l",
                str(root / "postgresql.log"),
                "-o",
                options,
                "-t",
                "30",
                "-w",
                "start",
            )
            run(
                "createdb",
                "-h",
                str(socket),
                "-U",
                DATABASE,
                "--no-password",
                "--template=template0",
                DATABASE,
            )
            engine = create_engine(
                URL.create(
                    "postgresql+psycopg",
                    username=DATABASE,
                    database=DATABASE,
                    query={"host": str(socket)},
                ),
                hide_parameters=True,
                connect_args={"connect_timeout": 5},
            )

            try:
                with engine.begin() as connection:
                    for statement in (
                        "CREATE TABLE stage_identity(owner text, schema_version int)",
                        "CREATE TABLE alembic_version(version_num text PRIMARY KEY)",
                        "CREATE TABLE process_control(role text PRIMARY KEY, "
                        "desired_state text, revision int)",
                        "CREATE TABLE batch_rows(id int PRIMARY KEY, payload text)",
                        "CREATE TABLE no_primary(payload text)",
                        "CREATE TABLE wide_text(id text PRIMARY KEY, payload text)",
                        "CREATE TABLE wide_composite(tenant text, item int, "
                        "payload text, "
                        "PRIMARY KEY(tenant,item))",
                    ):
                        connection.execute(text(statement))
                    connection.execute(
                        text(
                            "INSERT INTO stage_identity VALUES ('advance-screening',11)"
                        )
                    )
                    connection.execute(
                        text("INSERT INTO alembic_version VALUES (:head)"),
                        {"head": HEAD},
                    )
                    connection.execute(
                        text("INSERT INTO process_control VALUES (:role,'PAUSED',2)"),
                        [{"role": role} for role in ROLES],
                    )
                    connection.execute(
                        text("INSERT INTO batch_rows VALUES (:id,:payload)"),
                        [
                            {"id": index, "payload": "bounded native fixture " * 300}
                            for index in range(65)
                        ],
                    )
                    connection.execute(
                        text(
                            "INSERT INTO no_primary "
                            "SELECT left(payload,128) FROM batch_rows"
                        )
                    )
                    wide = [
                        {
                            "id": ("é", "A", "z", "Ä")[index % 4] + f"-{index:03}",
                            "payload": ("bounded fixture payload " * 6000)[:131072],
                            "item": index,
                        }
                        for index in range(65)
                    ]
                    connection.execute(
                        text("INSERT INTO wide_text VALUES (:id,:payload)"), wide
                    )
                    connection.execute(
                        text("INSERT INTO wide_composite VALUES (:id,:item,:payload)"),
                        wide,
                    )
                baseline_sql = (
                    "SELECT row_to_json(t)::text FROM public.wide_text t "
                    'ORDER BY id COLLATE "C"'
                )
                with engine.connect() as connection:
                    plan = connection.execute(
                        text("EXPLAIN (FORMAT JSON) " + baseline_sql)
                    ).scalar_one()

                def has_sort(value: Any) -> bool:
                    if isinstance(value, dict):
                        mapping = cast(dict[str, Any], value)
                        return mapping.get("Node Type") == "Sort" or any(
                            has_sort(part) for part in mapping.values()
                        )
                    return isinstance(value, list) and any(
                        has_sort(part) for part in cast(list[Any], value)
                    )

                assert has_sort(plan)
                try:
                    with engine.connect() as connection:
                        rows = (
                            connection.execution_options(stream_results=True)
                            .execute(text(baseline_sql))
                            .yield_per(ROW_BATCH)
                        )
                        list(rows.scalars())
                except DBAPIError as error:
                    assert getattr(error.orig, "sqlstate", None) == "53400"
                else:
                    raise AssertionError(
                        "wide baseline did not exceed the small temp budget"
                    )
                if arguments.baseline_only:
                    print(
                        json.dumps(
                            {
                                "code": "ASC_WIDE_RESTORE_BASELINE_REPRODUCED",
                                "sqlstate": "53400",
                                "temp_limit_kib": 1024,
                                "wide_rows": 65,
                                "wide_bytes_per_row": 131072,
                                "sort_plan_confirmed": True,
                            }
                        )
                    )
                    return
                statements: list[str] = []

                @event.listens_for(engine, "before_cursor_execute")
                def remember_statement(
                    _connection: Any,
                    _cursor: Any,
                    statement: str,
                    _parameters: Any,
                    _context: Any,
                    _executemany: Any,
                ) -> None:
                    statements[:] = [statement]

                try:
                    verified = contents(engine)
                except ValueError:
                    print(json.dumps({"synthetic_statement": statements[-1]}))
                    raise
                assert verified["schema_head"] == HEAD
                assert len(verified["tables"]) == 7
                assert verified["tables"]["batch_rows"]["rows"] == 65
                assert verified["tables"]["no_primary"]["rows"] == 65
                for table, ordering in (
                    ("wide_text", 'id COLLATE "C"'),
                    ("wide_composite", 'tenant COLLATE "C",item'),
                ):
                    with engine.connect() as connection:
                        connection.execute(text("SET LOCAL temp_file_limit='64MB'"))
                        reference = (
                            connection.execution_options(stream_results=True)
                            .execute(
                                text(
                                    "SELECT row_to_json(t)::text FROM "
                                    f"public.{table} t ORDER BY {ordering}"
                                )
                            )
                            .yield_per(ROW_BATCH)
                        )
                        digest, count = hashlib.sha256(), 0
                        for value in reference.scalars():
                            raw = value.encode()
                            digest.update(len(raw).to_bytes(8, "big"))
                            digest.update(raw)
                            count += 1
                    assert verified["tables"][table] == {
                        "rows": 65,
                        "sha256": digest.hexdigest(),
                    }
                    assert count == 65
                assert all(
                    row["desired_state"] == "PAUSED"
                    for row in verified["process_control"]
                )
                with engine.begin() as connection:
                    connection.execute(
                        text("UPDATE stage_identity SET owner='foreign'")
                    )
                try:
                    contents(engine)
                except ValueError as error:
                    assert str(error) == "ASC_INSTALL_DATABASE_RESTORE_IDENTITY_INVALID"
                else:
                    raise AssertionError("foreign identity was not rejected")
            finally:
                engine.dispose()
        finally:
            if (data / "postmaster.pid").exists():
                run("pg_ctl", "-D", str(data), "-m", "fast", "-t", "30", "-w", "stop")
        assert not (data / "postmaster.pid").exists()
        version = run("postgres", "--version").decode().strip()
        print(
            json.dumps(
                {
                    "code": "ASC_INSTALL_DATABASE_RESTORE_NATIVE_CHECK_PASSED",
                    "postgresql": version,
                    "tables": 7,
                    "rows": 266,
                    "batch": ROW_BATCH,
                    "foreign_identity_rejected": True,
                    "private_database_stopped": True,
                    "wide_text_and_composite_hashes_match": True,
                    "temp_limit_kib": 1024,
                }
            )
        )


if __name__ == "__main__":
    main()
