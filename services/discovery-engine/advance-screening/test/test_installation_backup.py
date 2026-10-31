"""Container backups keep exact owner scope, retries, private bytes and history."""

from __future__ import annotations

import json
import secrets
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlencode

import pytest

from advance_screening import installation_backup as backup
from advance_screening.database_backup_connection import CLIENT
from advance_screening.installation_journal import Journal, Result

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def source(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "database"
    root.mkdir(mode=0o700)
    password = secrets.token_urlsafe(24)
    query = {
        "host": ["sql-one.invalid:15432", "sql-two.invalid:25432"],
        "sslmode": "verify-full",
        "target_session_attrs": "read-write",
        "sslrootcert": "/run/secrets/database/ca.crt",
        "sslcert": "/run/secrets/database/client.crt",
        "sslkey": "/run/secrets/database/client.key",
    }
    files = {
        "url": (
            "postgresql+psycopg://advance_screening:"
            + quote(password, safe="")
            + "@/advance_screening?"
            + urlencode(query, doseq=True)
        ).encode(),
        "ca.crt": b"software-only CA",
        "client.crt": b"software-only certificate",
        "client.key": b"software-only key",
    }
    for name, raw in files.items():
        (root / name).write_bytes(raw)
        (root / name).chmod(0o600)
    return root, password


def stage(tmp_path: Path, own: Path, runner: backup.Runner) -> backup.Backup:
    digest = backup.fingerprint(own)
    journal = Journal(
        tmp_path / "backup",
        installation_id=INSTALLATION,
        role="control",
        project="existing-discovery",
        daemon_id="isolated-docker",
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "client": CLIENT,
            "source_sha256": digest,
        },
    )
    return backup.Backup(
        own, journal, digest, runner=runner, command=["fixture-pg_dump"]
    )


def success(
    arguments: Sequence[str], environment: dict[str, str], output: BinaryIO
) -> None:
    assert arguments[0] == "fixture-pg_dump"
    assert environment["PGSSLMODE"] == "verify-full"
    output.write(b"PGDMPsoftware-only snapshot")


def test_backup_repeat_from_new_process_reconciles_without_another_dump(
    tmp_path: Path,
) -> None:
    own, password = source(tmp_path)
    calls: list[int] = []
    private_files: list[Path] = []

    def run(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        assert password not in repr(args) and password not in repr(env)
        assert "PGPASSWORD" not in env
        assert env["PGHOST"] == "sql-one.invalid,sql-two.invalid"
        assert env["PGSSLKEY"] == str(own / "client.key")
        key = Path(env["PGPASSFILE"])
        assert key.stat().st_mode & 0o777 == 0o600
        assert password in key.read_text()
        private_files.append(key)
        calls.append(1)
        success(args, env, output)

    first = stage(tmp_path, own, run).run()
    before = {
        p.name: p.read_bytes() for p in (tmp_path / "backup").iterdir() if p.is_file()
    }
    second = stage(tmp_path, own, run).run()
    assert first == second and calls == [1]
    assert not any(p.exists() for p in private_files)
    assert first["restore_verified"] is False and first["runtime_switched"] is False
    assert password not in json.dumps(first)
    assert before == {p.name: p.read_bytes() for p in (tmp_path / "backup").iterdir()}


def test_interrupted_copy_is_retained_and_retry_gets_a_different_file(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)

    def fail(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        output.write(b"interrupted snapshot")
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FAILED")

    with pytest.raises(ValueError, match="BACKUP_FAILED"):
        stage(tmp_path, own, fail).run()
    previous = (tmp_path / "backup/snapshot-1.dump").read_bytes()
    result = stage(tmp_path, own, success).run()
    assert result["file"] == "snapshot-2.dump"
    assert (tmp_path / "backup/snapshot-1.dump").read_bytes() == previous


def test_three_failed_attempts_do_not_become_an_infinite_retry_loop(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)
    calls: list[int] = []

    def fail(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        calls.append(1)
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FAILED")

    for _ in range(3):
        with pytest.raises(ValueError, match="BACKUP_FAILED"):
            stage(tmp_path, own, fail).run()
    history = (tmp_path / "backup/installation-history.jsonl").read_bytes()
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        stage(tmp_path, own, fail).run()
    assert len(calls) == 3
    assert (tmp_path / "backup/installation-history.jsonl").read_bytes() == history


@pytest.mark.parametrize(
    "change", ["dump", "link", "permissions", "report", "credentials"]
)
def test_completed_drift_never_overwrites_the_previous_copy(
    tmp_path: Path, change: str
) -> None:
    own, _ = source(tmp_path)
    result = stage(tmp_path, own, success).run()
    dump = tmp_path / "backup" / result["file"]
    original = dump.read_bytes()
    if change == "dump":
        dump.write_bytes(b"PGDMPchanged snapshot")
    elif change == "link":
        previous = tmp_path / "previous.dump"
        dump.rename(previous)
        dump.symlink_to(previous)
    elif change == "permissions":
        dump.chmod(0o644)
    elif change == "report":
        report = tmp_path / "backup/database-backup.json"
        report.write_text(json.dumps({**result, "restore_verified": True}))
    else:
        (own / "client.key").write_bytes(b"rotated software-only key")
    with pytest.raises((OSError, ValueError)):
        stage(tmp_path, own, success).run()
    if change not in {"dump"}:
        assert dump.read_bytes() == original
    assert not (tmp_path / "backup/snapshot-2.dump").exists()


def test_lost_ack_after_report_is_reconciled_without_repeating_dump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own, _ = source(tmp_path)
    first = stage(tmp_path, own, success)
    append = first.journal.append

    def lost(phase: str, result: Result, code: str) -> None:
        if result == "COMPLETE":
            raise OSError("software-only lost ACK")
        append(phase, result, code)

    monkeypatch.setattr(first.journal, "append", lost)
    with pytest.raises(OSError):
        first.run()
    second = stage(tmp_path, own, success).run()
    assert second["file"] == "snapshot-1.dump"
    assert not (tmp_path / "backup/snapshot-2.dump").exists()


def test_subprocess_diagnostics_and_inherited_pg_options_are_not_published(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = secrets.token_urlsafe(32)
    monkeypatch.setenv("PGPASSWORD", marker)

    def fail(*args: object, **kwargs: object) -> None:
        assert kwargs["env"] == {"PGDATABASE": "advance_screening"}
        assert kwargs["timeout"] == 600
        raise subprocess.CalledProcessError(1, "fixture", stderr=marker.encode())

    monkeypatch.setattr(backup.subprocess, "run", fail)
    with (
        (tmp_path / "output").open("wb") as output,
        pytest.raises(ValueError, match="^ASC_INSTALL_DATABASE_BACKUP_FAILED$"),
    ):
        backup.execute(["fixture"], {"PGDATABASE": "advance_screening"}, output)


def test_pinned_client_has_private_libraries_and_no_host_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "lib").mkdir()
    (tmp_path / "bin/pg_dump").touch()
    (tmp_path / "lib/ld-linux-fixture.so.1").touch()
    monkeypatch.setattr(backup, "BUNDLE", tmp_path)
    command = backup.client("pg_dump")
    assert command == [
        str(tmp_path / "lib/ld-linux-fixture.so.1"),
        "--library-path",
        str(tmp_path / "lib"),
        str(tmp_path / "bin/pg_dump"),
    ]
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "FROM " + CLIENT + " AS installation-postgresql-client" in dockerfile
    with pytest.raises(ValueError, match="CLIENT_INVALID"):
        backup.client("arbitrary-shell")
    (tmp_path / "lib/ld-other.so.1").touch()
    with pytest.raises(ValueError, match="CLIENT_UNAVAILABLE"):
        backup.client("pg_dump")
