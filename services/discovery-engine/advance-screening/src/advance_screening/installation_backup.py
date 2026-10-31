"""Bounded owner database backup in Docker, without a socket or host paths."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, BinaryIO, cast

from .database_backup_connection import CLIENT, connection
from .installation_files import atomic
from .installation_journal import Journal, load, reason
from .installation_material import existing
from .installation_migration_material import read_file
from .json_codec import encode

BUNDLE = Path("/opt/aelev/postgresql-client")
SOURCE = Path("/var/lib/aelev-database")
ROOT = Path("/var/lib/aelev-database-backup")
Runner = Callable[[Sequence[str], dict[str, str], BinaryIO], None]
Auditor = Callable[[Path, float], dict[str, Any]]


def generation_fields(generation: str | None) -> dict[str, str]:
    """Validate additive metadata without inspecting a container path on the host."""
    if generation is not None:
        if (
            type(generation) is not str
            or re.fullmatch(r"[a-f0-9]{64}", generation) is None
        ):
            raise ValueError("ASC_INSTALL_DATABASE_GENERATION_INVALID")
        return {"generation_sha256": generation}
    return {}


def generation_root(root: Path, generation: str | None) -> Path:
    """Select an exact stopped generation, never an arbitrary caller path."""
    generation_fields(generation)
    if generation is not None:
        root = root / "generations" / generation
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("ASC_INSTALL_DATABASE_GENERATION_INVALID")
    return root


def credential_root(root: Path, source_sha256: str) -> Path:
    """Keep dated preparation archives apart without rebinding legacy journals."""
    if not generation_fields(source_sha256):
        raise ValueError("ASC_INSTALL_DATABASE_CREDENTIAL_GENERATION_INVALID")
    return generation_root(root / "credential-generations" / source_sha256, None)


def backup_plan(source_digest: str, generation: str | None = None) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "client": CLIENT,
        "source_sha256": source_digest,
        **generation_fields(generation),
    }


def source_audit(source: Path, deadline: float) -> dict[str, Any]:
    from .installation_snapshot_audit import audit

    return audit(source, deadline=deadline)


def client(tool: str) -> list[str]:
    """Use the pinned private loader, never a host command or arbitrary binary."""
    if tool not in {"pg_dump", "pg_restore"}:
        raise ValueError("ASC_INSTALL_DATABASE_CLIENT_INVALID")
    loaders = list((BUNDLE / "lib").glob("ld-*.so*"))
    binary = BUNDLE / "bin" / tool
    if (
        len(loaders) != 1
        or not loaders[0].is_file()
        or not binary.is_file()
        or loaders[0].is_symlink()
        or binary.is_symlink()
    ):
        raise ValueError("ASC_INSTALL_DATABASE_CLIENT_UNAVAILABLE")
    return [str(loaders[0]), "--library-path", str(BUNDLE / "lib"), str(binary)]


def execute(
    arguments: Sequence[str],
    environment: dict[str, str],
    output: BinaryIO,
    *,
    timeout: float = 600,
) -> None:
    """No inherited PG options, plaintext password, shell or diagnostic payload."""
    try:
        subprocess.run(
            arguments,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.PIPE,
            check=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_DEADLINE") from None
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FAILED") from None


def fingerprint(source: Path) -> str:
    """Bind this read-only copy to exact own credentials, never retain their bytes."""
    names = {"url", "ca.crt", "client.crt", "client.key"}
    if (source / "password").exists() or (source / "password").is_symlink():
        names.add("password")
    values = {name: read_file(source / name) for name in sorted(names)}
    for name, raw in values.items():
        if read_file(source / name) != raw:
            raise ValueError("ASC_INSTALL_DATABASE_CREDENTIALS_CHANGED")
    return hashlib.sha256(
        encode({name: hashlib.sha256(raw).hexdigest() for name, raw in values.items()})
    ).hexdigest()


def file_proof(path: Path) -> dict[str, Any]:
    """Stream the entire private dump; do not follow a replaced output file."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_gid != os.getgid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or stream.read(5) != b"PGDMP"
        ):
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FILE_INVALID")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        current = path.stat(follow_symlinks=False)
        if any(
            getattr(info, field) != getattr(other, field)
            for other in (after, current)
            for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        ):
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FILE_CHANGED")
    return {"file": path.name, "bytes": info.st_size, "sha256": digest}


class Backup:
    """Reconcile completion; retain failed bytes and allow at most three dumps."""

    def __init__(
        self,
        source: Path,
        journal: Journal,
        source_digest: str,
        *,
        runner: Runner = execute,
        command: Sequence[str] | None = None,
        generation: str | None = None,
        auditor: Auditor = source_audit,
    ) -> None:
        self.source, self.journal, self.source_digest = source, journal, source_digest
        self.runner = runner
        self.command = list(command) if command is not None else client("pg_dump")
        self.report = journal.root / "database-backup.json"
        self.plan = backup_plan(source_digest, generation)
        self.generation, self.auditor = generation, auditor
        self.baseline = journal.root / "source-database.json"
        self.deadline = time.monotonic() + 600
        if (
            generation is not None
            and journal.binding["plan_digest"]
            != hashlib.sha256(encode(self.plan)).hexdigest()
        ):
            raise ValueError("ASC_INSTALL_DATABASE_GENERATION_BINDING_CHANGED")

    def database_unchanged(self, *, publish: bool = False) -> None:
        if self.generation is None:
            return
        self.remaining()
        current = self.auditor(self.source, self.deadline)
        self.remaining()
        if len(encode(current)) > 65536:
            raise ValueError("ASC_INSTALL_DATABASE_SOURCE_PROOF_TOO_LARGE")
        if self.baseline.exists() or self.baseline.is_symlink():
            if json.loads(existing(self.baseline, 0o600)) != current:
                raise ValueError("ASC_INSTALL_DATABASE_SOURCE_CHANGED")
        elif self.report.exists() or self.report.is_symlink():
            raise ValueError("ASC_INSTALL_DATABASE_SOURCE_PROOF_MISSING")
        elif publish:
            atomic(self.baseline, encode(current))

    def remaining(self) -> float:
        value = self.deadline - time.monotonic()
        if self.generation is not None and value <= 0:
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_DEADLINE")
        return value

    def source_unchanged(self) -> None:
        if fingerprint(self.source) != self.source_digest:
            raise ValueError("ASC_INSTALL_DATABASE_CREDENTIALS_CHANGED")

    def result(self, proof: dict[str, Any]) -> dict[str, Any]:
        return {
            **self.plan,
            "installation_id": self.journal.binding["installation_id"],
            **proof,
            **(
                {"source_database": load(self.baseline, 65536)}
                if self.generation is not None
                else {}
            ),
            "restore_verified": False,
            "runtime_switched": False,
        }

    def verified(self) -> bool:
        self.source_unchanged()
        if self.baseline.exists() or self.baseline.is_symlink() or self.report.exists():
            self.database_unchanged()
        if self.report.is_symlink():
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_REPORT_CHANGED")
        if not self.report.exists():
            return False
        raw = load(self.report, 131072 if self.generation is not None else 4096)
        if not isinstance(raw, dict):
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_REPORT_CHANGED")
        report = cast(dict[str, Any], raw)
        filename = report.get("file")
        if not isinstance(filename, str) or filename not in {
            "snapshot-1.dump",
            "snapshot-2.dump",
            "snapshot-3.dump",
        }:
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_REPORT_CHANGED")
        valid = report == self.result(file_proof(self.journal.root / filename))
        self.source_unchanged()
        return valid

    def apply(self, operation: str) -> None:
        del operation  # Journal already persisted this attempt's exact intent.
        self.source_unchanged()
        self.database_unchanged(publish=True)
        attempt = sum(
            record["phase"] == "database" and record["result"] == "INTENT"
            for record in self.journal.records
        )
        if attempt not in {1, 2, 3}:
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_ATTEMPTS_EXHAUSTED")
        environment, pgpass = connection(self.source)
        for key in ("PGSSLROOTCERT", "PGSSLCERT", "PGSSLKEY"):
            environment[key] = str(self.source / Path(environment[key]).name)
        destination = self.journal.root / f"snapshot-{attempt}.dump"
        # An interrupted copy stays untouched. The next bounded attempt gets a
        # different file; a completed copy is reconciled before this method.
        descriptor = os.open(
            destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "wb") as output:
            with tempfile.TemporaryDirectory(prefix="asc-backup-") as temporary:
                password_file = Path(temporary).resolve(strict=True) / "pgpass"
                atomic(password_file, pgpass.encode())
                environment["PGPASSFILE"] = str(password_file)
                arguments = [
                    *self.command,
                    "--no-password",
                    "--format=custom",
                    "--no-owner",
                    "--no-acl",
                ]
                self.remaining()
                if self.generation is not None and self.runner is execute:
                    execute(arguments, environment, output, timeout=self.remaining())
                else:
                    self.runner(arguments, environment, output)
                self.remaining()
            output.flush()
            os.fsync(output.fileno())
        self.source_unchanged()
        proof = file_proof(destination)
        if self.report.exists() or self.report.is_symlink():
            raise ValueError("ASC_INSTALL_DATABASE_BACKUP_REPORT_CHANGED")
        atomic(self.report, encode(self.result(proof)))

    def run(self) -> dict[str, Any]:
        self.deadline = time.monotonic() + 600
        with self.journal.exclusive():
            attempts = sum(
                record["phase"] == "database" and record["result"] == "INTENT"
                for record in self.journal.records
            )
            if attempts >= 3 and not self.verified():
                raise ValueError("ASC_INSTALL_DATABASE_BACKUP_ATTEMPTS_EXHAUSTED")
            self.journal.perform(
                "database", apply=self.apply, verify=self.verified, repeat_safe=True
            )
        return load(self.report, 131072 if self.generation is not None else 4096)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--daemon-id", required=True)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--generation")
    profile.add_argument("--preparation", action="store_true")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        source_digest = fingerprint(SOURCE)
        journal = Journal(
            (
                credential_root(ROOT, source_digest)
                if arguments.preparation
                else generation_root(ROOT, arguments.generation)
            ),
            installation_id=arguments.installation_id,
            project=arguments.project,
            role="control",
            daemon_id=arguments.daemon_id,
            public_plan=backup_plan(source_digest, arguments.generation),
        )
        result = Backup(
            SOURCE, journal, source_digest, generation=arguments.generation
        ).run()
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
