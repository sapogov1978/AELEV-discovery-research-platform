"""Real isolated PostgreSQL: legacy dump, fresh generations and exact restoration."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import subprocess
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlencode

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from advance_screening import installation_backup as backup
from advance_screening import installation_restore as restore
from advance_screening.installation_files import atomic
from advance_screening.installation_journal import Journal
from advance_screening.installation_pki import authority, leaf
from advance_screening.installation_snapshot_audit import audit


def prove(root: Path) -> dict[str, Any]:
    installation = str(uuid.uuid4())
    data, socket, own = root / "source-data", root / "source-socket", root / "database"
    socket.mkdir(mode=0o700)
    own.mkdir(mode=0o700)
    ca, tls = root / "ca", root / "tls"
    authority(ca, installation)
    leaf(
        tls,
        ca,
        name="server",
        uri="spiffe://fixture.test/source",
        server_name="localhost",
    )
    leaf(tls, ca, name="advance_screening", uri="spiffe://fixture.test/backup")
    for name, source in {
        "ca.crt": ca / "ca.crt",
        "client.crt": tls / "advance_screening.crt",
        "client.key": tls / "advance_screening.key",
    }.items():
        atomic(own / name, source.read_bytes())
    query = {
        "host": "localhost:15432",
        "sslmode": "verify-full",
        "target_session_attrs": "read-write",
        "sslrootcert": "/run/secrets/database/ca.crt",
        "sslcert": "/run/secrets/database/client.crt",
        "sslkey": "/run/secrets/database/client.key",
        "connect_timeout": "3",
    }
    atomic(
        own / "url",
        (
            "postgresql+psycopg://advance_screening:"
            + secrets.token_urlsafe(24)
            + "@/advance_screening?"
            + urlencode(query)
        ).encode(),
    )
    environment = {
        "PATH": str(restore.BIN) + ":/usr/bin:/bin",
        "LANG": "C",
        "TZ": "UTC",
    }

    def run(tool: str, *arguments: str) -> bytes:
        result = subprocess.run(
            [str(restore.BIN / tool), *arguments],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
        )
        if result.returncode:
            raise ValueError("SNAPSHOT_FIXTURE_POSTGRES_COMMAND_FAILED")
        return result.stdout

    run(
        "initdb",
        "-D",
        str(data),
        "--auth-local=trust",
        "--auth-host=reject",
        "--no-locale",
        "--encoding=UTF8",
        "--username=advance_screening",
    )
    atomic(
        data / "pg_hba.conf",
        b"local all all trust\n"
        b"hostssl advance_screening advance_screening 127.0.0.1/32 cert\n"
        b"hostssl advance_screening advance_screening ::1/128 cert\n",
    )
    options = shlex.join(
        [
            "-c",
            "listen_addresses=localhost",
            "-c",
            "port=15432",
            "-c",
            "unix_socket_directories=" + str(socket),
            "-c",
            "ssl=on",
            "-c",
            "ssl_ca_file=" + str(ca / "ca.crt"),
            "-c",
            "ssl_cert_file=" + str(tls / "server.crt"),
            "-c",
            "ssl_key_file=" + str(tls / "server.key"),
            "-c",
            "shared_buffers=16MB",
            "-c",
            "max_connections=8",
            "-c",
            "timezone=Europe/Belgrade",
            "-c",
            "autovacuum=off",
        ]
    )
    engine = None
    try:
        run(
            "pg_ctl",
            "-D",
            str(data),
            "-l",
            str(root / "source.log"),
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
            "-p",
            "15432",
            "-U",
            "advance_screening",
            "--template=template0",
            "advance_screening",
        )
        engine = create_engine(
            URL.create(
                "postgresql+psycopg",
                username="advance_screening",
                database="advance_screening",
                query={"host": str(socket), "port": "15432"},
            ),
            hide_parameters=True,
            poolclass=NullPool,
        )
        with engine.begin() as connection:
            for statement in (
                "CREATE TABLE stage_identity(owner text,schema_version int)",
                "CREATE TABLE alembic_version(version_num text PRIMARY KEY)",
                "CREATE TABLE process_control(role text PRIMARY KEY,"
                "desired_state text,revision int)",
                "CREATE TABLE batch_rows(id int PRIMARY KEY,payload text)",
                "CREATE TABLE no_primary(payload text)",
                "CREATE TABLE temporal(key text PRIMARY KEY,"
                "at timestamptz,elapsed interval,payload bytea)",
            ):
                connection.execute(text(statement))
            connection.execute(
                text("INSERT INTO stage_identity VALUES ('advance-screening',11)")
            )
            connection.execute(
                text("INSERT INTO alembic_version VALUES (:head)"),
                {"head": restore.HEAD},
            )
            connection.execute(
                text("INSERT INTO process_control VALUES (:role,:state,:revision)"),
                [
                    {
                        "role": role,
                        "state": (
                            "RUNNING" if role in {"consumer", "outbox"} else "PAUSED"
                        ),
                        "revision": 3 if role in {"consumer", "outbox"} else 2,
                    }
                    for role in sorted(restore.ROLES)
                ],
            )
            connection.execute(
                text(
                    "INSERT INTO batch_rows SELECT n,'immutable bounded fixture' "
                    "FROM generate_series(1,65) n"
                )
            )
            connection.execute(
                text("INSERT INTO no_primary SELECT payload FROM batch_rows")
            )
            connection.execute(
                text(
                    "INSERT INTO temporal VALUES (:key,'2026-10-22T12:00:00+02:00',"
                    "'1 day 02:03:04',:payload)"
                ),
                [
                    {"key": key, "payload": b"bounded-fixture"}
                    for key in ("Я", "A", "á")
                ],
            )
        source_digest = backup.fingerprint(own)
        calls: list[str] = []

        def dump(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
            calls.append("dump")
            backup.execute(args, env, output)

        def component(generation: str | None) -> backup.Backup:
            journal = Journal(
                backup.generation_root(root / "backup", generation),
                installation_id=installation,
                role="control",
                project="snapshot-fixture",
                daemon_id="fixture-docker",
                public_plan=backup.backup_plan(source_digest, generation),
            )
            return backup.Backup(
                own, journal, source_digest, generation=generation, runner=dump
            )

        legacy = component(None).run()
        original = (root / "backup" / legacy["file"]).read_bytes()
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO batch_rows VALUES(66,'after legacy backup')")
            )
        first = component("a" * 64).run()
        if first["source_database"]["tables"]["batch_rows"]["rows"] != 66:
            raise ValueError("FRESH_SOURCE_NOT_CAPTURED")
        if component("a" * 64).run() != first or len(calls) != 2:
            raise ValueError("GENERATION_REPEAT_CHANGED")
        source = backup.generation_root(root / "backup", "a" * 64)
        proof = restore.archive(
            source,
            installation_id=installation,
            project="snapshot-fixture",
            daemon_id="fixture-docker",
            generation="a" * 64,
        )
        journal = Journal(
            backup.generation_root(root / "restore", "a" * 64),
            installation_id=installation,
            role="control",
            project="snapshot-fixture",
            daemon_id="fixture-docker",
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "kind": "isolated-database-restore",
                "archive": proof,
            },
        )
        restored = restore.Restoration(source, journal, proof).run()
        if restored["database"] != first["source_database"]:
            raise ValueError("SOURCE_RESTORATION_MISMATCH")
        if restore.Restoration(source, journal, proof).run() != restored:
            raise ValueError("RESTORATION_REPEAT_CHANGED")
        with engine.connect():
            try:
                audit(own, deadline=time.monotonic() + 30)
            except ValueError as error:
                if str(error) != "ASC_INSTALL_DATABASE_WRITERS_NOT_QUIESCED":
                    raise
            else:
                raise ValueError("ACTIVE_SOURCE_CLIENT_NOT_REJECTED")
        os.environ["PGOPTIONS"] = "-c application_name=untrusted-fixture"
        try:
            try:
                audit(own, deadline=time.monotonic() + 30)
            except ValueError as error:
                if str(error) != "ASC_INSTALL_DATABASE_INHERITED_OPTIONS_FORBIDDEN":
                    raise
            else:
                raise ValueError("INHERITED_OPTIONS_NOT_REJECTED")
        finally:
            os.environ.pop("PGOPTIONS")
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO no_primary VALUES ('a later source change')")
            )
        try:
            component("a" * 64).run()
        except ValueError as error:
            if str(error) != "ASC_INSTALL_DATABASE_SOURCE_CHANGED":
                raise
        else:
            raise ValueError("CHANGED_SOURCE_NOT_REJECTED")
        second = component("b" * 64).run()
        if (
            second["source_database"]["tables"]["no_primary"]["rows"] != 66
            or len(calls) != 3
        ):
            raise ValueError("SECOND_GENERATION_INVALID")
        if (
            root / "backup" / legacy["file"]
        ).read_bytes() != original or hashlib.sha256(original).hexdigest() != legacy[
            "sha256"
        ]:
            raise ValueError("LEGACY_ARCHIVE_CHANGED")
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE process_control SET desired_state='RUNNING' "
                    "WHERE role='worker'"
                )
            )
        try:
            audit(own, deadline=time.monotonic() + 30)
        except ValueError as error:
            if str(error) != "ASC_INSTALL_DATABASE_QUEUE_NOT_PAUSED":
                raise
        else:
            raise ValueError("RUNNING_QUEUE_NOT_REJECTED")
        return {
            "owner": "advance-screening",
            "generation_is_software_scope_fixture": True,
            "postgresql": run("postgres", "--version").decode().strip(),
            "mtls_source": True,
            "legacy_preserved": True,
            "pg_dump_calls": len(calls),
            "generation_repeat_without_dump": True,
            "restore_repeat_without_new_database": True,
            "full_source_equals_restored": True,
            "active_client_rejected": True,
            "changed_source_rejected": True,
            "inherited_options_rejected": True,
            "running_queue_rejected": True,
            "first_generation_tables": len(first["source_database"]["tables"]),
            "first_generation_rows": sum(
                table["rows"] for table in first["source_database"]["tables"].values()
            ),
            "source_controls": first["source_database"]["process_control"],
            "working_runtime_changed": False,
            "queue_resumed": False,
        }
    finally:
        if engine is not None:
            engine.dispose()
        if (data / "postmaster.pid").exists():
            run("pg_ctl", "-D", str(data), "-m", "fast", "-t", "30", "-w", "stop")


def main() -> None:
    os.umask(0o077)
    if os.getuid() != 10001:
        raise ValueError("ISOLATED_UNPRIVILEGED_PROOF_REQUIRED")
    root = Path("/tmp/snapshot-proof-state")
    if root.exists() or root.is_symlink():
        raise ValueError("FRESH_SNAPSHOT_PROOF_ROOT_REQUIRED")
    root.mkdir(mode=0o700)
    result = prove(root)
    result["source_stopped"] = True
    atomic(root / "result.json", json.dumps(result, sort_keys=True).encode())
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
