"""Restoration is own, offline, durable, bounded and never switches runtime."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, NoReturn

import pytest
from test_installation_backup import INSTALLATION, source, stage, success

from advance_screening import installation_restore as restore
from advance_screening.installation_files import atomic
from advance_screening.installation_journal import Journal, Result
from advance_screening.json_codec import encode


def prepared(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    own, _ = source(tmp_path)
    stage(tmp_path, own, success).run()
    directory = tmp_path / "backup"
    proof = restore.archive(
        directory,
        installation_id=INSTALLATION,
        project="existing-discovery",
        daemon_id="isolated-docker",
    )
    return directory, proof


def fixture_copy(dump: Path, root: Path) -> dict[str, Any]:
    assert dump.name == "snapshot-1.dump"
    root.mkdir(mode=0o700)
    data = root / "data"
    data.mkdir(mode=0o700)
    atomic(data / "PG_VERSION", b"17\n")
    return {"schema_head": "software-only", "tables": {}, "process_control": []}


def component(
    tmp_path: Path,
    source: Path,
    proof: dict[str, Any],
    runner: restore.RestoreRunner = fixture_copy,
) -> restore.Restoration:
    journal = Journal(
        tmp_path / "restore",
        installation_id=INSTALLATION,
        project="existing-discovery",
        daemon_id="isolated-docker",
        role="control",
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "kind": "isolated-database-restore",
            "archive": proof,
        },
    )
    return restore.Restoration(source, journal, proof, runner=runner)


def test_backup_chain_is_required_and_repeat_never_restarts_database(
    tmp_path: Path,
) -> None:
    source, proof = prepared(tmp_path)
    calls: list[Path] = []

    def run(dump: Path, root: Path) -> dict[str, Any]:
        calls.append(root)
        return fixture_copy(dump, root)

    first = component(tmp_path, source, proof, run).run()
    before = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
    second = component(tmp_path, source, proof, run).run()
    assert first == second and len(calls) == 1
    assert first["restore_verified"] is True and first["runtime_switched"] is False
    assert before == {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}


def test_archive_verification_never_chmods_or_initializes_the_readonly_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, proof = prepared(tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> NoReturn:
        pytest.fail(
            "read-only verification must not repair permissions or create files"
        )

    monkeypatch.setattr(Path, "chmod", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    assert (
        restore.archive(
            source,
            installation_id=INSTALLATION,
            project="existing-discovery",
            daemon_id="isolated-docker",
        )
        == proof
    )


@pytest.mark.parametrize(
    "change", ["report", "data", "link", "mode", "artifact", "pid"]
)
def test_drift_never_rebuilds_or_overwrites_completed_copy(
    tmp_path: Path,
    change: str,
) -> None:
    source, proof = prepared(tmp_path)
    result = component(tmp_path, source, proof).run()
    root = tmp_path / "restore"
    path = root / "attempt-1/data/PG_VERSION"
    if change == "report":
        atomic(
            root / "database-restore.json", encode({**result, "runtime_switched": True})
        )
    elif change == "artifact":
        atomic(root / "attempt-1/database.json", b"{}")
    elif change == "data":
        atomic(path, b"different software fixture")
    elif change == "mode":
        path.chmod(0o644)
    elif change == "pid":
        atomic(root / "attempt-1/data/postmaster.pid", b"software-only PID")
    else:
        path.rename(path.with_suffix(".old"))
        path.symlink_to(path.with_suffix(".old"))
    with pytest.raises((OSError, ValueError)):
        component(tmp_path, source, proof).run()
    assert not (root / "attempt-2").exists()


def test_interrupted_restore_keeps_files_and_uses_a_new_directory(
    tmp_path: Path,
) -> None:
    source, proof = prepared(tmp_path)

    def fail(dump: Path, root: Path) -> dict[str, Any]:
        fixture_copy(dump, root)
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")

    with pytest.raises(ValueError, match="DEADLINE"):
        component(tmp_path, source, proof, fail).run()
    previous = (tmp_path / "restore/attempt-1/data/PG_VERSION").read_bytes()
    result = component(tmp_path, source, proof).run()
    assert result["attempt"] == 2
    assert (tmp_path / "restore/attempt-1/data/PG_VERSION").read_bytes() == previous


def test_three_attempts_are_not_replenished_by_new_helpers(tmp_path: Path) -> None:
    source, proof = prepared(tmp_path)

    def fail(dump: Path, root: Path) -> dict[str, Any]:
        fixture_copy(dump, root)
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")

    for _ in range(3):
        with pytest.raises(ValueError, match="DEADLINE"):
            component(tmp_path, source, proof, fail).run()
    history = (tmp_path / "restore/installation-history.jsonl").read_bytes()
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        component(tmp_path, source, proof, fail).run()
    assert (tmp_path / "restore/installation-history.jsonl").read_bytes() == history


def test_lost_completion_ack_does_not_restore_a_second_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, proof = prepared(tmp_path)
    first = component(tmp_path, source, proof)
    original = first.journal.append

    def lost(phase: str, result: Result, code: str) -> None:
        if result == "COMPLETE":
            raise OSError("software-only lost ACK")
        original(phase, result, code)

    monkeypatch.setattr(first.journal, "append", lost)
    with pytest.raises(OSError):
        first.run()
    result = component(tmp_path, source, proof).run()
    assert result["attempt"] == 1
    assert not (tmp_path / "restore/attempt-2").exists()


@pytest.mark.parametrize(
    "change", ["owner", "identity", "size", "hash", "history", "plan"]
)
def test_foreign_or_changed_source_is_rejected_before_new_state(
    tmp_path: Path,
    change: str,
) -> None:
    source, _ = prepared(tmp_path)
    path = source / "database-backup.json"
    report = json.loads(path.read_bytes())
    if change == "owner":
        report["owner"] = "another"
    elif change == "identity":
        report["installation_id"] = "another"
    elif change == "size":
        report["bytes"] = restore.MAX_ARCHIVE + 1
    elif change == "hash":
        report["sha256"] = "a" * 64
    elif change == "plan":
        report["source_sha256"] = "a" * 64
    else:
        atomic(source / "installation-history.jsonl", b"torn")
    atomic(path, encode(report))
    with pytest.raises(ValueError):
        restore.archive(
            source,
            installation_id=INSTALLATION,
            project="existing-discovery",
            daemon_id="isolated-docker",
        )
    assert not (tmp_path / "restore").exists()


def test_restore_reader_honors_the_backup_writer_lock(tmp_path: Path) -> None:
    source, proof = prepared(tmp_path)
    journal = stage(tmp_path, tmp_path / "database", success).journal
    with journal.exclusive(), pytest.raises(ValueError, match="ARCHIVE_BUSY"):
        component(tmp_path, source, proof).run()


def test_empty_directories_are_part_of_the_restored_proof(tmp_path: Path) -> None:
    source, proof = prepared(tmp_path)
    component(tmp_path, source, proof).run()
    (tmp_path / "restore/attempt-1/unknown").mkdir(mode=0o700)
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        component(tmp_path, source, proof).run()


@pytest.mark.parametrize("change", ["mode", "bytes"])
def test_completed_drift_is_not_cleared_by_restoring_the_original_file(
    tmp_path: Path,
    change: str,
) -> None:
    source, proof = prepared(tmp_path)
    component(tmp_path, source, proof).run()
    path = tmp_path / "restore/attempt-1/data/PG_VERSION"
    original = path.read_bytes()
    if change == "mode":
        path.chmod(0o644)
    else:
        atomic(path, b"changed")
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        component(tmp_path, source, proof).run()
    atomic(path, original)
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        component(tmp_path, source, proof).run()
    assert not (tmp_path / "restore/attempt-2").exists()


def test_native_restore_refuses_insufficient_disk_before_starting_postgres(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def low_disk(_: object) -> os.statvfs_result:
        return os.statvfs_result((4096, 4096, 100, 100, 1, 0, 0, 0, 0, 255))

    def forbidden(*_args: Any, **_kwargs: Any) -> NoReturn:
        pytest.fail("insufficient disk must not launch a process")

    monkeypatch.setattr(restore.os, "statvfs", low_disk)
    monkeypatch.setattr(restore.subprocess, "Popen", forbidden)
    with pytest.raises(ValueError, match="DISK_BUDGET"):
        restore.restore_database(tmp_path / "source.dump", tmp_path / "attempt")


def test_generation_uses_a_short_private_ephemeral_socket_not_its_deep_data_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sockets: list[Path] = []
    deep = tmp_path / "generations" / ("a" * 64) / "attempt-1"

    def copied(dump: Path, root: Path, socket: Path) -> dict[str, Any]:
        assert dump == tmp_path / "source.dump" and root == deep
        assert socket.is_dir() and socket.stat().st_mode & 0o777 == 0o700
        assert len(str(socket / ".s.PGSQL.5432").encode()) < 104
        assert not socket.is_relative_to(deep)
        sockets.append(socket)
        return {"fixture": True}

    monkeypatch.setattr(restore, "_restore_database", copied)
    assert restore.restore_database(tmp_path / "source.dump", deep) == {"fixture": True}
    assert len(sockets) == 1 and not sockets[0].exists()


def test_shared_restore_deadline_never_spawns_a_command_after_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter([0.0, 901.0, 901.0])
    monkeypatch.setattr(restore.time, "monotonic", lambda: next(ticks))

    def available(_path: object) -> os.statvfs_result:
        return os.statvfs_result(
            (1, 1, 20 * 1024**3, 20 * 1024**3, 20 * 1024**3, 0, 0, 0, 0, 255)
        )

    def forbidden(*_args: Any, **_kwargs: Any) -> NoReturn:
        pytest.fail("an expired shared budget must not start another command")

    monkeypatch.setattr(restore.os, "statvfs", available)
    monkeypatch.setattr(restore.subprocess, "Popen", forbidden)
    with pytest.raises(ValueError, match="ASC_INSTALL_DATABASE_RESTORE_DEADLINE"):
        restore.restore_database(tmp_path / "source.dump", tmp_path / "attempt")


@pytest.mark.parametrize("failure", ["command", "read_deadline"])
def test_native_failure_stops_only_the_private_server_and_does_not_inherit_pgoptions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    monkeypatch.setenv("PGOPTIONS", "untrusted inherited option")
    monkeypatch.setenv("PGPASSWORD", "untrusted inherited password")

    def available(_path: object) -> os.statvfs_result:
        return os.statvfs_result(
            (1, 1, 20 * 1024**3, 20 * 1024**3, 20 * 1024**3, 0, 0, 0, 0, 255)
        )

    monkeypatch.setattr(restore.os, "statvfs", available)
    commands: list[list[str]] = []
    root = tmp_path / "attempt"

    class Child:
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            commands.append(args)
            assert (
                "PGOPTIONS" not in kwargs["env"] and "PGPASSWORD" not in kwargs["env"]
            )
            assert kwargs["stdout"] is kwargs["stderr"]
            self.returncode = (
                1 if failure == "command" and Path(args[0]).name == "pg_restore" else 0
            )
            if Path(args[0]).name == "initdb":
                (root / "data").mkdir(mode=0o700)
            if Path(args[0]).name == "pg_ctl" and args[-1] == "start":
                atomic(root / "data/postmaster.pid", b"software-only")
            if Path(args[0]).name == "pg_ctl" and args[-1] == "stop":
                (root / "data/postmaster.pid").unlink()

        def poll(self) -> int:
            return self.returncode

    disposed: list[bool] = []

    class FakeEngine:
        def dispose(self) -> None:
            disposed.append(True)

    def fake_engine(*_args: Any, **_kwargs: Any) -> FakeEngine:
        return FakeEngine()

    def expired(_engine: Any, *, deadline: float | None = None) -> NoReturn:
        assert deadline is not None
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_DEADLINE")

    monkeypatch.setattr(restore.subprocess, "Popen", Child)
    monkeypatch.setattr(restore, "create_engine", fake_engine)
    monkeypatch.setattr(restore, "contents", expired)
    with pytest.raises(
        ValueError, match="COMMAND_FAILED" if failure == "command" else "DEADLINE"
    ):
        restore.restore_database(tmp_path / "source.dump", root)
    assert disposed == ([] if failure == "command" else [True])
    assert [Path(args[0]).name for args in commands] == [
        "initdb",
        "pg_ctl",
        "createdb",
        "pg_restore",
        "pg_ctl",
    ]
    assert commands[-1][-1] == "stop"
    start = commands[1]
    assert "listen_addresses=" in start[start.index("-o") + 1]
    assert not (root / "data/postmaster.pid").exists()


@pytest.mark.parametrize("failure", ["deadline", "disk"])
def test_native_monitor_terminates_only_its_own_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    children: list[Any] = []
    free = iter([20 * 1024**3, 1 if failure == "disk" else 20 * 1024**3])

    def space(_: object) -> os.statvfs_result:
        return os.statvfs_result(
            (1, 1, 20 * 1024**3, 20 * 1024**3, next(free), 0, 0, 0, 0, 255)
        )

    monkeypatch.setattr(restore.os, "statvfs", space)
    ticks = iter([0.0, 0.0, 0.0, 61.0 if failure == "deadline" else 1.0])
    monkeypatch.setattr(restore.time, "monotonic", lambda: next(ticks))

    class Child:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.returncode: int | None = None
            self.terminated = False
            children.append(self)

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15

        def wait(self, *, timeout: float) -> int:
            assert timeout == 5 and self.terminated
            return -15

    monkeypatch.setattr(restore.subprocess, "Popen", Child)
    code = "DEADLINE" if failure == "deadline" else "DISK_BUDGET"
    with pytest.raises(ValueError, match=code):
        restore.restore_database(tmp_path / "unused.dump", tmp_path / "attempt")
    assert len(children) == 1 and children[0].terminated
