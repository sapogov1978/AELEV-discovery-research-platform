"""Restore a verified own archive into a networkless, non-working database."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any, cast

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from .database_backup_connection import CLIENT
from .installation_backup import (
    backup_plan,
    credential_root,
    file_proof,
    generation_fields,
    generation_root,
)
from .installation_files import atomic
from .installation_journal import Journal, load, reason
from .installation_material import existing
from .installation_restore_rows import table_rows
from .json_codec import encode
from .repository import HEAD, ROLES

SOURCE = Path("/var/lib/aelev-database-backup")
ROOT = Path("/var/lib/aelev-database-restore")
DATABASE = "advance_screening_restore"
BIN = Path("/usr/lib/postgresql/17/bin")
MAX_ARCHIVE = 2 * 1024**3
MAX_RESTORED = 16 * 1024**3
DISK_RESERVE = 1024**3
ROW_BATCH = 32
RESTORE_SECONDS = 900
RestoreRunner = Callable[[Path, Path], dict[str, Any]]


@contextmanager
def archive_lock(source: Path) -> Generator[None]:
    """Hold the completed backup's existing lock without writing its volume."""
    descriptor = os.open(source / "installation.lock", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_LOCK_INVALID")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_BUSY") from None
        yield
    finally:
        os.close(descriptor)


def archive(
    source: Path,
    *,
    installation_id: str,
    project: str,
    daemon_id: str,
    generation: str | None = None,
) -> dict[str, Any]:
    """Require the exact completed backup journal and full immutable dump hash."""
    raw = json.loads(existing(source / "database-backup.json", 0o600))
    if not isinstance(raw, dict):
        raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_INVALID")
    report = cast(dict[str, Any], raw)
    fields = {
        "owner",
        "schema_version",
        "client",
        "source_sha256",
        "installation_id",
        "file",
        "bytes",
        "sha256",
        "restore_verified",
        "runtime_switched",
    }
    generation_fields(generation)
    if generation is not None:
        fields |= {"generation_sha256", "source_database"}
    if (
        set(report) != fields
        or report.get("owner") != "advance-screening"
        or type(report.get("schema_version")) is not int
        or report["schema_version"] != 1
        or report.get("client") != CLIENT
        or report.get("installation_id") != installation_id
        or report.get("file")
        not in {"snapshot-1.dump", "snapshot-2.dump", "snapshot-3.dump"}
        or type(report.get("bytes")) is not int
        or not 5 <= report["bytes"] <= MAX_ARCHIVE
        or any(
            not isinstance(report.get(key), str)
            or re.fullmatch(r"[a-f0-9]{64}", report[key]) is None
            for key in ("sha256", "source_sha256")
        )
        or report.get("restore_verified") is not False
        or report.get("runtime_switched") is not False
        or (generation is not None and report.get("generation_sha256") != generation)
        or (
            generation is not None
            and report.get("source_database")
            != load(source / "source-database.json", 65536)
        )
    ):
        raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_INVALID")
    value = report
    plan = backup_plan(value["source_sha256"], generation)
    original = Journal(
        source,
        installation_id=installation_id,
        project=project,
        daemon_id=daemon_id,
        role="control",
        public_plan=plan,
        read_only=True,
    )
    if load(source / "deployment-binding.json") != original.binding:
        raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_BINDING_CHANGED")
    records = [row for row in original.replay() if row["phase"] == "database"]
    if not records or records[-1]["result"] != "COMPLETE":
        raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_NOT_COMPLETE")
    path = source / value["file"]
    if path.stat(follow_symlinks=False).st_size > MAX_ARCHIVE or file_proof(path) != {
        key: value[key] for key in ("file", "bytes", "sha256")
    }:
        raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_CHANGED")
    return value


def tree_proof(root: Path) -> dict[str, Any]:
    """Hash every stopped PGDATA file; do not follow links or ignore empty dirs."""
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_TREE_INVALID")
    if (root / "postmaster.pid").exists():
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_STILL_RUNNING")
    digest, count, size = hashlib.sha256(), 0, 0
    pending = [root]
    while pending:
        directory = pending.pop()
        if (directory / "postmaster.pid").exists():
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_STILL_RUNNING")
        info = directory.stat(follow_symlinks=False)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_gid != os.getgid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_TREE_INVALID")
        digest.update(encode({"directory": str(directory.relative_to(root))}) + b"\n")
        for path in sorted(directory.iterdir(), key=lambda p: p.name):
            before = path.stat(follow_symlinks=False)
            if stat.S_ISDIR(before.st_mode):
                pending.append(path)
                continue
            count += 1
            size += before.st_size
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.getuid()
                or before.st_gid != os.getgid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or count > 100000
                or size > MAX_RESTORED
            ):
                raise ValueError("ASC_INSTALL_DATABASE_RESTORE_TREE_INVALID")
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                opened = os.fstat(stream.fileno())
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
            current = path.stat(follow_symlinks=False)
            if any(
                getattr(before, field) != getattr(other, field)
                for other in (opened, after, current)
                for field in (
                    "st_dev",
                    "st_ino",
                    "st_mode",
                    "st_nlink",
                    "st_uid",
                    "st_gid",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                )
            ):
                raise ValueError("ASC_INSTALL_DATABASE_RESTORE_TREE_CHANGED")
            digest.update(
                encode(
                    {
                        "file": str(path.relative_to(root)),
                        "bytes": before.st_size,
                        "sha256": sha,
                    }
                )
                + b"\n"
            )
    return {"files": count, "bytes": size, "sha256": digest.hexdigest()}


def contents(
    engine: Engine, *, deadline: float | None = None, database: str = DATABASE
) -> dict[str, Any]:
    """Expose safe SQL failure classes, never database statements or values."""
    try:
        return _contents(engine, deadline=deadline, database=database)
    except DBAPIError as error:
        sqlstate = getattr(error.orig, "sqlstate", None)
        category = {
            "53400": "QUERY_LIMIT",
            "57014": "QUERY_DEADLINE",
        }.get(sqlstate if isinstance(sqlstate, str) else "", "QUERY_FAILED")
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_" + category) from None
    except SQLAlchemyError:
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_QUERY_FAILED") from None


def _contents(
    engine: Engine, *, deadline: float | None = None, database: str = DATABASE
) -> dict[str, Any]:
    """Read every table including identity, offsets, control and model state."""

    def check_deadline() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")

    check_deadline()
    if database not in {DATABASE, "advance_screening"}:
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_SCOPE_INVALID")
    tables: dict[str, Any] = {}
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        connection.execute(text("SET LOCAL statement_timeout='120s'"))
        for setting in (
            "SET LOCAL TIME ZONE 'UTC'",
            "SET LOCAL DateStyle='ISO, YMD'",
            "SET LOCAL IntervalStyle='postgres'",
            "SET LOCAL bytea_output='hex'",
        ):
            connection.execute(text(setting))
        if (
            connection.execute(text("SELECT current_database()")).scalar_one()
            != database
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_SCOPE_INVALID")
        if tuple(
            connection.execute(
                text("SELECT owner,schema_version FROM stage_identity")
            ).one()
        ) != ("advance-screening", 11):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_IDENTITY_INVALID")
        head = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        if head != HEAD:
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_SCHEMA_MISMATCH")
        control = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT role,desired_state,revision FROM process_control "
                    "ORDER BY role"
                )
            ).mappings()
        ]
        if {row["role"] for row in control} != set(ROLES) or any(
            row["desired_state"] not in {"RUNNING", "PAUSED"} for row in control
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_CONTROL_INVALID")
        inspector = inspect(connection)
        for table in sorted(inspector.get_table_names(schema="public")):
            check_deadline()
            quoted = engine.dialect.identifier_preparer.quote(table)
            primary = inspector.get_pk_constraint(table, schema="public")[
                "constrained_columns"
            ]
            collatable = set(
                connection.execute(
                    text(
                        "SELECT attname FROM pg_attribute "
                        "WHERE attrelid=to_regclass(:relation) "
                        "AND attnum>0 AND NOT attisdropped AND attcollation<>0"
                    ),
                    {"relation": "public." + quoted},
                )
                .yield_per(ROW_BATCH)
                .scalars()
            )
            order = (
                ",".join(
                    engine.dialect.identifier_preparer.quote(key)
                    + (' COLLATE "C"' if key in collatable else "")
                    for key in primary
                )
                if primary
                else 'row_to_json(t)::text COLLATE "C"'
            )
            sha, count = hashlib.sha256(), 0
            with closing(
                table_rows(
                    connection, engine, table, primary, order, ROW_BATCH, check_deadline
                )
            ) as values:
                for value in values:
                    check_deadline()
                    raw = value.encode()
                    sha.update(len(raw).to_bytes(8, "big"))
                    sha.update(raw)
                    count += 1
            tables[table] = {"rows": count, "sha256": sha.hexdigest()}
    check_deadline()
    return {"schema_head": head, "tables": tables, "process_control": control}


def restore_database(dump: Path, root: Path) -> dict[str, Any]:
    """Start only private PostgreSQL over its Unix socket, never a TCP endpoint."""
    # Generation paths are deliberately long and immutable. Unix sockets have
    # a much shorter OS limit; only this ephemeral directory lives outside PGDATA.
    with tempfile.TemporaryDirectory(prefix="asc-pg-", dir="/tmp") as temporary:
        return _restore_database(dump, root, Path(temporary))


def _restore_database(dump: Path, root: Path, socket: Path) -> dict[str, Any]:
    root.mkdir(mode=0o700)
    disk = os.statvfs(root)
    available = disk.f_bavail * disk.f_frsize
    if available < MAX_RESTORED + DISK_RESERVE:
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DISK_BUDGET")
    operation_deadline = time.monotonic() + RESTORE_SECONDS
    data = root / "data"
    environment = {
        "PATH": str(BIN) + ":/usr/bin:/bin",
        "HOME": str(root),
        "LANG": "C",
        "TZ": "UTC",
    }
    log = os.open(root / "commands.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(log, "wb") as output:

        def run(tool: str, arguments: Sequence[str], timeout: int = 600) -> None:
            child: subprocess.Popen[bytes] | None = None
            try:
                deadline = time.monotonic() + timeout
                if tool != "pg_ctl" or arguments[-1] != "stop":
                    deadline = min(deadline, operation_deadline)
                    if time.monotonic() >= deadline:
                        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")
                child = subprocess.Popen(
                    [str(BIN / tool), *arguments],
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                )
                while child.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")
                    space = os.statvfs(root)
                    free = space.f_bavail * space.f_frsize
                    if tool != "pg_ctl" and (
                        free < DISK_RESERVE or available - free > MAX_RESTORED
                    ):
                        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DISK_BUDGET")
                    with suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=min(0.25, remaining))
                if child.returncode != 0:
                    raise ValueError("ASC_INSTALL_DATABASE_RESTORE_COMMAND_FAILED")
            except OSError:
                raise ValueError(
                    "ASC_INSTALL_DATABASE_RESTORE_COMMAND_FAILED"
                ) from None
            finally:
                if child is not None and child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)

        run(
            "initdb",
            [
                "-D",
                str(data),
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
                "--encoding=UTF8",
                "--username=" + DATABASE,
            ],
            60,
        )
        # pg_ctl parses -o as shell words. All values are fixed own paths and
        # shlex-quoted, not an inherited PGOPTIONS or caller-provided command.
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
                "max_wal_size=128MB",
                "-c",
                "temp_file_limit=262144",
                "-c",
                "fsync=on",
                "-c",
                "synchronous_commit=on",
                "-c",
                "autovacuum=off",
            ]
        )
        try:
            run(
                "pg_ctl",
                [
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
                ],
                45,
            )
            common = ["-h", str(socket), "-U", DATABASE, "--no-password"]
            run("createdb", [*common, "--template=template0", DATABASE], 30)
            run(
                "pg_restore",
                [
                    *common,
                    "--dbname=" + DATABASE,
                    "--no-owner",
                    "--no-acl",
                    "--exit-on-error",
                    "--single-transaction",
                    str(dump),
                ],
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
                result = contents(engine, deadline=operation_deadline)
            finally:
                engine.dispose()
        finally:
            if (data / "postmaster.pid").exists():
                run(
                    "pg_ctl",
                    ["-D", str(data), "-m", "fast", "-t", "30", "-w", "stop"],
                    45,
                )
        output.flush()
        os.fsync(output.fileno())
    return result


class Restoration:
    """Persist exact intent; retain interrupted copies and reconcile lost ACKs."""

    def __init__(
        self,
        source: Path,
        journal: Journal,
        proof: dict[str, Any],
        *,
        runner: RestoreRunner = restore_database,
    ) -> None:
        self.source, self.journal, self.proof, self.runner = (
            source,
            journal,
            proof,
            runner,
        )
        self.report = journal.root / "database-restore.json"

    def unchanged(self) -> None:
        if (
            archive(
                self.source,
                **{
                    key: self.journal.binding[key]
                    for key in ("installation_id", "project", "daemon_id")
                },
                generation=self.proof.get("generation_sha256"),
            )
            != self.proof
        ):
            raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_CHANGED")

    def verified(self) -> bool:
        self.unchanged()
        if not self.report.exists() and not self.report.is_symlink():
            return False
        report = json.loads(existing(self.report, 0o600))
        if not isinstance(report, dict):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_REPORT_CHANGED")
        value = cast(dict[str, Any], report)
        attempt = value.get("attempt")
        if (
            type(attempt) is not int
            or attempt not in {1, 2, 3}
            or set(value)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "archive",
                "attempt",
                "database",
                "restored_tree",
                "restore_verified",
                "runtime_switched",
            }
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_REPORT_CHANGED")
        root = self.journal.root / f"attempt-{attempt}"
        return (
            value["owner"] == "advance-screening"
            and type(value["schema_version"]) is int
            and value["schema_version"] == 1
            and value["installation_id"] == self.journal.binding["installation_id"]
            and value["archive"] == self.proof
            and value["restore_verified"] is True
            and value["runtime_switched"] is False
            and value["database"] == load(root / "database.json")
            and (
                "generation_sha256" not in self.proof
                or value["database"] == self.proof["source_database"]
            )
            and value["restored_tree"] == tree_proof(root)
        )

    def apply(self, operation: str) -> None:
        del operation
        self.unchanged()
        attempt = sum(
            row["phase"] == "verify" and row["result"] == "INTENT"
            for row in self.journal.records
        )
        if attempt not in {1, 2, 3}:
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_ATTEMPTS_EXHAUSTED")
        root = self.journal.root / f"attempt-{attempt}"
        if root.exists() or root.is_symlink():
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_ATTEMPT_PRESERVED")
        restored = self.runner(self.source / self.proof["file"], root)
        self.unchanged()
        if (
            "generation_sha256" in self.proof
            and restored != self.proof["source_database"]
        ):
            raise ValueError("ASC_INSTALL_DATABASE_SOURCE_RESTORE_MISMATCH")
        atomic(root / "database.json", encode(restored))
        value = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": self.journal.binding["installation_id"],
            "archive": self.proof,
            "attempt": attempt,
            "database": restored,
            "restored_tree": tree_proof(root),
            "restore_verified": True,
            "runtime_switched": False,
        }
        if self.report.exists() or self.report.is_symlink():
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_REPORT_CHANGED")
        atomic(self.report, encode(value))

    def confirm(self) -> bool:
        """Confirmed damage after completion is sticky even for malformed files."""
        try:
            return self.verified()
        except (OSError, ValueError):
            previous = next(
                (
                    row
                    for row in reversed(self.journal.records)
                    if row["phase"] == "verify"
                ),
                None,
            )
            if previous is not None and previous["result"] == "COMPLETE":
                self.journal.append("verify", "DRIFT", "ASC_INSTALL_RESOURCE_CHANGED")
                raise ValueError("ASC_INSTALL_RESOURCE_CHANGED") from None
            raise

    def run(self) -> dict[str, Any]:
        with archive_lock(self.source), self.journal.exclusive():
            attempts = sum(
                row["phase"] == "verify" and row["result"] == "INTENT"
                for row in self.journal.records
            )
            previous = next(
                (
                    row
                    for row in reversed(self.journal.records)
                    if row["phase"] == "verify"
                ),
                None,
            )
            completed = previous is not None and previous["result"] == "COMPLETE"
            if attempts >= 3 and not completed and not self.confirm():
                raise ValueError("ASC_INSTALL_DATABASE_RESTORE_ATTEMPTS_EXHAUSTED")
            self.journal.perform(
                "verify", apply=self.apply, verify=self.confirm, repeat_safe=True
            )
        return cast(dict[str, Any], load(self.report))


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installation-id", "project", "daemon-id"):
        parser.add_argument("--" + name, required=True)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--generation")
    profile.add_argument("--preparation-source")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        binding = {
            key: getattr(arguments, key)
            for key in ("installation_id", "project", "daemon_id")
        }
        source = (
            credential_root(SOURCE, arguments.preparation_source)
            if arguments.preparation_source is not None
            else generation_root(SOURCE, arguments.generation)
        )
        with archive_lock(source):
            proof = archive(source, **binding, generation=arguments.generation)
        if (
            arguments.preparation_source is not None
            and proof["source_sha256"] != arguments.preparation_source
        ):
            raise ValueError("ASC_INSTALL_DATABASE_ARCHIVE_BINDING_CHANGED")
        plan = {
            "owner": "advance-screening",
            "schema_version": 1,
            "kind": "isolated-database-restore",
            "archive": proof,
        }
        journal = Journal(
            (
                credential_root(ROOT, arguments.preparation_source)
                if arguments.preparation_source is not None
                else generation_root(ROOT, arguments.generation)
            ),
            role="control",
            public_plan=plan,
            **binding,
        )
        result = Restoration(source, journal, proof).run()
        sys.stdout.buffer.write(encode(result) + b"\n")
    except Exception as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
