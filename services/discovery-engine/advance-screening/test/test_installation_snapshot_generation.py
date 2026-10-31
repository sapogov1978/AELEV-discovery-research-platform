"""A stopped generation cannot reuse a legacy dump or silently change its source."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from test_installation_backup import INSTALLATION, source, stage, success
from test_installation_restore import component as restoration
from test_installation_restore import fixture_copy

from advance_screening import installation_backup as backup
from advance_screening import installation_restore as restore
from advance_screening.installation_journal import Journal


def component(
    root: Path,
    own: Path,
    generation: str,
    database: dict[str, Any],
    runner: backup.Runner = success,
) -> backup.Backup:
    digest = backup.fingerprint(own)
    journal = Journal(
        backup.generation_root(root, generation),
        installation_id=INSTALLATION,
        role="control",
        project="existing-discovery",
        daemon_id="isolated-docker",
        public_plan=backup.backup_plan(digest, generation),
    )
    return backup.Backup(
        own,
        journal,
        digest,
        generation=generation,
        auditor=lambda _source, _deadline: copy.deepcopy(database),
        runner=runner,
        command=["fixture-pg_dump"],
    )


def test_new_generation_is_distinct_from_legacy_and_repeats_without_dump(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)
    legacy = stage(tmp_path, own, success).run()
    previous = (tmp_path / "backup" / legacy["file"]).read_bytes()
    current: dict[str, Any] = {
        "schema_head": "software-only",
        "tables": {},
        "process_control": [],
    }
    count = [0]

    def run(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        count[0] += 1
        success(args, env, output)

    first = component(tmp_path / "backup", own, "a" * 64, current, run).run()
    assert (
        first["generation_sha256"] == "a" * 64 and first["source_database"] == current
    )
    assert "generation_sha256" not in legacy
    assert component(tmp_path / "backup", own, "a" * 64, current, run).run() == first
    assert (
        count == [1] and (tmp_path / "backup" / legacy["file"]).read_bytes() == previous
    )
    directory = backup.generation_root(tmp_path / "backup", "a" * 64)
    proof = restore.archive(
        directory,
        installation_id=INSTALLATION,
        project="existing-discovery",
        daemon_id="isolated-docker",
        generation="a" * 64,
    )
    assert proof == first
    restored = restoration(tmp_path, directory, proof).run()
    assert restored["archive"] == first
    for wrong in (None, "b" * 64):
        with pytest.raises(ValueError, match="ARCHIVE_"):
            restore.archive(
                directory,
                installation_id=INSTALLATION,
                project="existing-discovery",
                daemon_id="isolated-docker",
                generation=wrong,
            )


def test_source_change_during_dump_never_admits_or_retries_that_generation(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)
    current = {"rows": 1}
    calls = [0]

    def changed(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        calls[0] += 1
        success(args, env, output)
        current["rows"] = 2

    with pytest.raises(ValueError, match="DATABASE_SOURCE_CHANGED"):
        component(tmp_path / "backup", own, "a" * 64, current, changed).run()
    with pytest.raises(ValueError, match="DATABASE_SOURCE_CHANGED"):
        component(tmp_path / "backup", own, "a" * 64, current, changed).run()
    assert calls == [1]
    directory = backup.generation_root(tmp_path / "backup", "a" * 64)
    with pytest.raises(ValueError, match="ARCHIVE_NOT_COMPLETE"):
        restore.archive(
            directory,
            installation_id=INSTALLATION,
            project="existing-discovery",
            daemon_id="isolated-docker",
            generation="a" * 64,
        )


def test_generation_has_its_own_three_attempts_and_retains_all_partials(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)
    calls = [0]

    def fail(_args: Sequence[str], _env: dict[str, str], output: BinaryIO) -> None:
        calls[0] += 1
        output.write(b"partial-frozen-snapshot")
        raise ValueError("ASC_INSTALL_DATABASE_BACKUP_FAILED")

    for _ in range(3):
        with pytest.raises(ValueError, match="BACKUP_FAILED"):
            component(tmp_path / "backup", own, "a" * 64, {"rows": 1}, fail).run()
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        component(tmp_path / "backup", own, "a" * 64, {"rows": 1}, fail).run()
    assert calls == [3]
    assert (
        len(
            list((tmp_path / "backup/generations" / ("a" * 64)).glob("snapshot-*.dump"))
        )
        == 3
    )


@pytest.mark.parametrize("generation", ["../escape", "A" * 64, "a" * 63, True])
def test_invalid_generation_is_never_a_path_or_new_budget(
    tmp_path: Path, generation: Any
) -> None:
    with pytest.raises(ValueError, match="GENERATION_INVALID"):
        backup.generation_root(tmp_path, generation)
    assert not list(tmp_path.iterdir())


def test_generation_symlink_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "generations").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="GENERATION_INVALID"):
        backup.generation_root(tmp_path, "a" * 64)


def test_restoration_itself_rejects_content_mismatch_before_publishing_success(
    tmp_path: Path,
) -> None:
    own, _ = source(tmp_path)
    baseline: dict[str, Any] = {
        "schema_head": "software-only",
        "tables": {},
        "process_control": [],
    }
    proof = component(tmp_path / "backup", own, "a" * 64, baseline).run()
    directory = backup.generation_root(tmp_path / "backup", "a" * 64)

    def changed_copy(dump: Path, root: Path) -> dict[str, Any]:
        return {**fixture_copy(dump, root), "tables": {"changed": True}}

    with pytest.raises(ValueError, match="SOURCE_RESTORE_MISMATCH"):
        restoration(tmp_path, directory, proof, changed_copy).run()
    assert not (tmp_path / "restore/database-restore.json").exists()
    assert (tmp_path / "restore/attempt-1/data/PG_VERSION").exists()


def test_generation_dump_cannot_publish_after_the_shared_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own, _ = source(tmp_path)
    clock = [0.0]
    monkeypatch.setattr(backup.time, "monotonic", lambda: clock[0])

    def expired(args: Sequence[str], env: dict[str, str], output: BinaryIO) -> None:
        success(args, env, output)
        clock[0] = 601.0

    with pytest.raises(ValueError, match="BACKUP_DEADLINE"):
        component(tmp_path / "backup", own, "a" * 64, {"rows": 1}, expired).run()
    directory = backup.generation_root(tmp_path / "backup", "a" * 64)
    assert not (directory / "database-backup.json").exists()
    assert (directory / "snapshot-1.dump").exists()
