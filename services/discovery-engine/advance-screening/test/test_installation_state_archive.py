"""Cold-volume byte preservation, WAL replay and bounded recoverable attempts."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest

from advance_screening import installation_state_archive as archive
from advance_screening.installation_journal import Journal, load

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def fixture(tmp_path: Path) -> tuple[Path, Journal]:
    source = tmp_path / "source"
    source.mkdir(mode=0o700)
    (source / "empty").mkdir(mode=0o700)
    (source / "вложенный").mkdir(mode=0o750)
    (source / "вложенный" / "pending-message").write_bytes(b"exact-pending-bytes")
    (source / "lock").touch(mode=0o600)
    journal = Journal(
        tmp_path / "target",
        installation_id=INSTALLATION,
        role="control",
        project="test-owner",
        daemon_id="test-engine",
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "generation": "frozen",
        },
    )
    return source, journal


def snapshot(source: Path, journal: Journal) -> archive.Snapshot:
    return archive.Snapshot(source, journal, deadline=time.monotonic() + 30)


def test_copy_includes_all_bytes_empty_directories_unicode_and_file_metadata(
    tmp_path: Path,
) -> None:
    source, journal = fixture(tmp_path)
    before = archive.tree(source, time.monotonic() + 30)
    result = snapshot(source, journal).run()
    path = journal.root / result["archive"]["file"]
    assert result["source"] == before
    assert result["archive"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["runtime_switched"] is False
    assert archive.archive_tree(path, time.monotonic() + 30) == before
    assert archive.tree(source, time.monotonic() + 30) == before
    with tarfile.open(path) as tar:
        items = {v.name: v for v in tar}
    assert items["empty"].isdir()
    assert items["вложенный"].mode == 0o750
    assert items["lock"].size == 0
    assert set(items) == {
        ".",
        "empty",
        "lock",
        "вложенный",
        "вложенный/pending-message",
    }
    assert path.stat().st_mode & 0o777 == 0o600


def test_completed_snapshot_repeats_without_new_archive_or_attempt(
    tmp_path: Path,
) -> None:
    source, journal = fixture(tmp_path)
    first = snapshot(source, journal).run()
    previous = {p.name: p.read_bytes() for p in journal.root.iterdir() if p.is_file()}
    assert snapshot(source, journal).run() == first
    assert {
        p.name: p.read_bytes() for p in journal.root.iterdir() if p.is_file()
    } == previous
    assert len(journal.records) == 2


def test_verified_archive_does_not_read_or_change_the_now_live_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, journal = fixture(tmp_path)
    result = snapshot(source, journal).run()
    before = {p.name: p.read_bytes() for p in journal.root.iterdir() if p.is_file()}
    (source / "lock").write_bytes(b"new writer progressed")

    def forbidden(_root: Path, _deadline: float) -> dict[str, Any]:
        pytest.fail("must not read live source")

    monkeypatch.setattr(archive, "tree", forbidden)
    assert snapshot(source, journal).verified_archive(result) == result
    assert before == {
        p.name: p.read_bytes() for p in journal.root.iterdir() if p.is_file()
    }


@pytest.mark.parametrize("defect", ["bytes", "binding", "receipt", "history"])
def test_archive_only_verification_rejects_changed_frozen_artifacts(
    tmp_path: Path,
    defect: str,
) -> None:
    source, journal = fixture(tmp_path)
    result = snapshot(source, journal).run()
    if defect == "bytes":
        path = journal.root / result["archive"]["file"]
        with path.open("ab") as stream:
            stream.write(b"changed")
    elif defect == "binding":
        (journal.root / "deployment-binding.json").write_text("{}")
    elif defect == "receipt":
        result = {**result, "runtime_switched": True}
    else:
        (journal.root / "installation-history.jsonl").write_text("")
    with pytest.raises(ValueError, match="ASC_INSTALL_STATE_ARCHIVE_"):
        snapshot(source, journal).verified_archive(result)


@pytest.mark.parametrize(
    "defect", ["bytes", "mode", "new-file", "removed", "root-mode"]
)
def test_completed_source_drift_is_not_accepted_as_a_new_baseline(
    tmp_path: Path, defect: str
) -> None:
    source, journal = fixture(tmp_path)
    snapshot(source, journal).run()
    target = source / "lock"
    if defect == "bytes":
        target.write_bytes(b"changed")
    elif defect == "mode":
        target.chmod(0o644)
    elif defect == "new-file":
        (source / "new").touch()
    elif defect == "removed":
        target.unlink()
    else:
        source.chmod(0o750)
    with pytest.raises(
        ValueError, match="ASC_INSTALL_STATE_ARCHIVE_|ASC_INSTALL_RESOURCE_CHANGED"
    ):
        snapshot(source, journal).run()
    assert len(list(journal.root.glob("snapshot-*.tar"))) == 1


@pytest.mark.parametrize("defect", ["symlink", "hardlink", "fifo", "symlink-directory"])
def test_links_and_special_files_are_never_followed(
    tmp_path: Path, defect: str
) -> None:
    source, journal = fixture(tmp_path)
    target = source / "unexpected"
    if defect == "symlink":
        target.symlink_to(source / "lock")
    elif defect == "hardlink":
        os.link(source / "lock", target)
    elif defect == "fifo":
        os.mkfifo(target)
    else:
        target.symlink_to(source / "empty", target_is_directory=True)
    with pytest.raises(ValueError, match="TREE_INVALID"):
        snapshot(source, journal).run()
    assert not (journal.root / "state-backup.json").exists()


def test_deadline_does_not_publish_completion_or_delete_partial_bytes(
    tmp_path: Path,
) -> None:
    source, journal = fixture(tmp_path)
    with pytest.raises(ValueError, match="DEADLINE"):
        archive.Snapshot(source, journal, deadline=time.monotonic() - 1).run()
    assert not (journal.root / "state-backup.json").exists()
    assert journal.records[-1]["result"] == "UNCONFIRMED"


def test_failed_attempts_are_bounded_and_previous_partial_files_survive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, journal = fixture(tmp_path)
    original = archive.entries
    copies = 0

    def broken(path: Path, deadline: float) -> Any:
        nonlocal copies
        copies += 1
        if copies % 2 == 0:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_DEADLINE")
        return original(path, deadline)

    monkeypatch.setattr(archive, "entries", broken)
    old: dict[str, bytes] = {}
    for expected in (1, 2, 3):
        with pytest.raises(ValueError, match="DEADLINE"):
            snapshot(source, journal).run()
        paths = {p.name: p.read_bytes() for p in journal.root.glob("snapshot-*.tar")}
        assert len(paths) == expected
        assert all(paths[name] == raw for name, raw in old.items())
        old = paths
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        snapshot(source, journal).run()
    assert len([r for r in journal.records if r["result"] == "INTENT"]) == 3


def test_corrupted_report_is_rejected_without_new_archive(tmp_path: Path) -> None:
    source, journal = fixture(tmp_path)
    snapshot(source, journal).run()
    (journal.root / "state-backup.json").write_text('{"archive": []}')
    with pytest.raises(ValueError, match="REPORT_CHANGED"):
        snapshot(source, journal).run()
    assert len(list(journal.root.glob("snapshot-*.tar"))) == 1


def test_lost_completion_after_report_is_reconciled_without_a_second_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, journal = fixture(tmp_path)
    append = journal.append

    def interrupted(phase: str, result: Any, code: str) -> None:
        if result == "COMPLETE":
            raise RuntimeError("fixture observer disconnected")
        append(phase, result, code)

    monkeypatch.setattr(journal, "append", interrupted)
    with pytest.raises(RuntimeError, match="observer disconnected"):
        snapshot(source, journal).run()
    previous = (journal.root / "snapshot-1.tar").read_bytes()
    monkeypatch.setattr(journal, "append", append)
    result = snapshot(source, journal).run()
    assert result["archive"]["file"] == "snapshot-1.tar"
    assert (journal.root / "snapshot-1.tar").read_bytes() == previous
    assert len(list(journal.root.glob("snapshot-*.tar"))) == 1
    assert [v["result"] for v in journal.records] == ["INTENT", "COMPLETE"]


def test_partial_archive_is_not_a_valid_completed_copy(tmp_path: Path) -> None:
    source, journal = fixture(tmp_path)
    first = snapshot(source, journal).run()
    path = journal.root / first["archive"]["file"]
    path.write_bytes(path.read_bytes()[:100])
    with pytest.raises((ValueError, tarfile.TarError)):
        snapshot(source, journal).run()
    assert len(list(journal.root.glob("snapshot-*.tar"))) == 1


def test_full_raw_archive_restores_committed_wal_not_present_in_the_main_file(
    tmp_path: Path,
) -> None:
    source, journal = fixture(tmp_path)
    database = source / "publisher.sqlite"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sqlite3,os,sys; c=sqlite3.connect(sys.argv[1]); "
            "c.execute('PRAGMA journal_mode=WAL'); "
            "c.execute('PRAGMA synchronous=FULL'); "
            "c.execute('CREATE TABLE pending(sequence INTEGER PRIMARY KEY,"
            "payload BLOB)'); "
            "c.execute('INSERT INTO pending VALUES(7,?)',(b\"immutable-pending\",)); "
            "c.commit(); os._exit(0)",
            str(database),
        ],
        check=True,
        timeout=10,
    )
    assert Path(str(database) + "-wal").stat().st_size > 0
    before = archive.tree(source, time.monotonic() + 30)
    report = snapshot(source, journal).run()
    restored = tmp_path / "restore"
    restored.mkdir()
    with tarfile.open(journal.root / report["archive"]["file"]) as tar:
        # This is new test data in an empty test directory, not a working restore.
        tar.extractall(restored, filter="data")
    with sqlite3.connect(restored / "publisher.sqlite") as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("SELECT * FROM pending").fetchall() == [
            (7, b"immutable-pending")
        ]
    assert archive.tree(source, time.monotonic() + 30) == before
    assert load(journal.root / "state-backup.json") == report
