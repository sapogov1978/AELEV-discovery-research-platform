"""Exercise migration failure boundaries without Docker or private state copies."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tools import infrastructure_dependency as dependency
from tools import infrastructure_upgrade as migration


def release(version: str, files: dict[str, bytes]) -> tuple[dict, bytes]:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as stream:
        for name, data in files.items():
            member = zipfile.ZipInfo(name)
            member.external_attr = (
                0o100755 if name.endswith(".py") else 0o100644
            ) << 16
            stream.writestr(member, data)
    data = output.getvalue()
    return {
        "schema_version": 2,
        "repository": dependency.REPOSITORY,
        "version": version,
        "source_commit": version[-1] * 40,
        "archive_url": "unused",
        "archive_sha256": dependency.digest(data),
        "excluded_roots": [".codex", "graphify-out"],
        "files": {
            name: {"sha256": dependency.digest(value), "text": True}
            for name, value in files.items()
        },
    }, data


class InfrastructureUpgradeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.environment = mock.patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.old, old_data = release(
            "1.1.1",
            {
                "compose.yml": b"services: {}\n",
                "bootstrap.py": b"old\n",
                "removed.txt": b"removed\n",
                "stable.txt": b"stable\n",
            },
        )
        self.new, self.archive = release(
            "1.1.2",
            {
                "compose.yml": b"services: {new: {}}\n",
                "bootstrap.py": b"new\n",
                "added/new.txt": b"added\n",
                "stable.txt": b"stable\n",
            },
        )
        (self.root / "dependencies").mkdir()
        self.pin = self.root / "dependencies/infrastructure.lock.json"
        self.pin.write_text(json.dumps(self.old))
        self.previous = self.root / "previous.lock.json"
        self.previous.write_text(json.dumps(self.old))
        with mock.patch.object(dependency, "download", return_value=old_data):
            self.home = dependency.ensure(self.root)
        self.pin.write_text(json.dumps(self.new))
        for relative in (
            ".env",
            "owner/secrets/key",
            "owner/runtime/journal.db",
            "runtime/local.log",
        ):
            path = self.home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private state\n")
            path.chmod(0o600)
        self.private = self.private_state()

    def private_state(self) -> dict:
        result = {}
        for relative in (
            ".env",
            "owner/secrets/key",
            "owner/runtime/journal.db",
            "runtime/local.log",
        ):
            path = self.home / relative
            state = path.stat()
            result[relative] = (
                path.read_bytes(),
                state.st_mode,
                state.st_uid,
                state.st_gid,
                state.st_ino,
                state.st_mtime_ns,
                path.parent.stat().st_ino,
            )
        return result

    def run_upgrade(self, *, rollback: bool = False) -> None:
        with mock.patch.object(dependency, "download", return_value=self.archive):
            dependency.upgrade(self.root, self.previous, rollback=rollback)

    def test_upgrade_repeat_and_rollback_preserve_private_inodes_and_executables(
        self,
    ) -> None:
        with self.assertRaisesRegex(ValueError, "EXPLICIT_MIGRATION"):
            dependency.ensure(self.root)
        stable_inode = (self.home / "stable.txt").stat().st_ino
        self.run_upgrade()
        self.assertFalse(dependency.verify(self.root))
        self.assertEqual((self.home / "bootstrap.py").stat().st_mode & 0o777, 0o755)
        self.assertFalse((self.home / "removed.txt").exists())
        self.assertEqual((self.home / "stable.txt").stat().st_ino, stable_inode)
        with mock.patch.object(dependency, "download") as download:
            dependency.ensure(self.root)
            dependency.upgrade(self.root, self.previous)
            download.assert_not_called()
        self.assertEqual(self.private_state(), self.private)
        self.run_upgrade(rollback=True)
        self.assertFalse(dependency.verify(self.root, self.old))
        self.assertEqual((self.home / "removed.txt").read_bytes(), b"removed\n")
        self.assertFalse((self.home / "added/new.txt").exists())
        self.assertEqual(self.private_state(), self.private)
        self.pin.write_text(json.dumps(self.old))
        dependency.ensure(self.root)

    def test_foreign_edit_and_new_path_collision_fail_before_download(self) -> None:
        for relative in ("bootstrap.py", "added/new.txt"):
            with self.subTest(relative=relative):
                path = self.home / relative
                previous = path.read_bytes() if path.exists() else None
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"operator edit")
                with mock.patch.object(dependency, "download") as download:
                    with self.assertRaisesRegex(ValueError, "CHANGED|OCCUPIED"):
                        dependency.upgrade(self.root, self.previous)
                    download.assert_not_called()
                if previous is None:
                    path.unlink()
                else:
                    path.write_bytes(previous)
        self.assertEqual(self.private_state(), self.private)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits are required")
    def test_mode_only_change_and_rollback_preserve_public_inode(self) -> None:
        path = self.home / "stable.txt"
        path.chmod(0o600)
        original = path.stat()
        self.run_upgrade()
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
        self.run_upgrade(rollback=True)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(path.read_bytes(), b"stable\n")
        self.assertEqual(self.private_state(), self.private)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits are required")
    def test_interrupted_mode_change_replays_or_rolls_back_without_download(
        self,
    ) -> None:
        for rollback in (False, True):
            with self.subTest(rollback=rollback):
                path = self.home / "stable.txt"
                path.chmod(0o600)
                original = path.stat()
                update_mode = migration.update_public_mode

                def interrupt(target: Path, mode: int) -> None:
                    update_mode(target, mode)
                    if target == path:
                        raise OSError("injected after mode change")

                with mock.patch.object(
                    migration, "update_public_mode", side_effect=interrupt
                ):
                    with self.assertRaisesRegex(OSError, "injected"):
                        self.run_upgrade()
                with self.assertRaisesRegex(ValueError, "UPGRADE_PENDING"):
                    dependency.ensure(self.root)
                with mock.patch.object(dependency, "download") as download:
                    dependency.upgrade(self.root, self.previous, rollback=rollback)
                    download.assert_not_called()
                expected = 0o600 if rollback else 0o644
                self.assertEqual(path.stat().st_mode & 0o777, expected)
                self.assertEqual(path.stat().st_ino, original.st_ino)
                self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
                self.assertEqual(self.private_state(), self.private)
                if not rollback:
                    self.run_upgrade(rollback=True)

    def test_invalid_archive_cannot_change_any_public_file(self) -> None:
        with mock.patch.object(dependency, "download", return_value=b"broken"):
            with self.assertRaises(zipfile.BadZipFile):
                dependency.upgrade(self.root, self.previous)
        self.assertFalse(dependency.verify(self.root, self.old))
        self.assertFalse((self.home / "runtime/dependency-upgrade.json").exists())

    def test_partial_update_blocks_ensure_and_reconciles_without_download(self) -> None:
        original = migration.atomic_write
        writes = []

        def fail_after_replace(path: Path, data: bytes, mode: int = 0o600) -> None:
            original(path, data, mode)
            if path == self.home / "bootstrap.py":
                writes.append(path)
                raise OSError("injected interruption after replacement")

        with mock.patch.object(
            migration, "atomic_write", side_effect=fail_after_replace
        ):
            with self.assertRaisesRegex(OSError, "injected"):
                self.run_upgrade()
        self.assertTrue(writes)
        with self.assertRaisesRegex(ValueError, "UPGRADE_PENDING"):
            dependency.ensure(self.root)
        with mock.patch.object(dependency, "download") as download:
            dependency.upgrade(self.root, self.previous)
            download.assert_not_called()
        self.assertFalse(dependency.verify(self.root))
        self.assertEqual(self.private_state(), self.private)

    def test_partial_update_can_be_rolled_back_without_download(self) -> None:
        original = migration.atomic_write

        def stop(path: Path, data: bytes, mode: int = 0o600) -> None:
            original(path, data, mode)
            if path == self.home / "compose.yml":
                raise OSError("injected")

        with mock.patch.object(migration, "atomic_write", side_effect=stop):
            with self.assertRaises(OSError):
                self.run_upgrade()
        with mock.patch.object(dependency, "download") as download:
            dependency.upgrade(self.root, self.previous, rollback=True)
            download.assert_not_called()
        self.assertFalse(dependency.verify(self.root, self.old))
        self.assertEqual(self.private_state(), self.private)

    def test_recovery_rejects_unrelated_edits_and_corrupt_backup_before_writes(
        self,
    ) -> None:
        self.run_upgrade()
        journal_path = next((self.home / "runtime/dependency-migrations").iterdir())
        saved = journal_path.read_text()
        journal = json.loads(saved)
        journal["changes"]["bootstrap.py"]["before"]["content"] = "Y29ycnVwdA=="
        journal_path.write_text(json.dumps(journal))
        with self.assertRaisesRegex(ValueError, "JOURNAL_INVALID"):
            self.run_upgrade(rollback=True)
        self.assertFalse(dependency.verify(self.root))
        journal_path.write_text(saved)
        (self.home / "stable.txt").write_bytes(b"operator edit")
        with self.assertRaisesRegex(ValueError, "SOURCE_CHANGED"):
            self.run_upgrade(rollback=True)
        self.assertEqual((self.home / "bootstrap.py").read_bytes(), b"new\n")

    def test_other_checkout_cannot_enter_busy_shared_installation(self) -> None:
        other = self.root / "other-checkout"
        (other / "dependencies").mkdir(parents=True)
        (other / "dependencies/infrastructure.lock.json").write_text(
            json.dumps(self.old)
        )
        with mock.patch.dict(os.environ, {"DRP_INFRASTRUCTURE_HOME": str(self.home)}):
            with dependency.operation(self.root):
                with self.assertRaisesRegex(ValueError, "DEPENDENCY_BUSY"):
                    dependency.ensure(other)
        self.assertFalse((other / "runtime/dependencies/infrastructure.lock").exists())

    def test_marker_replacement_interruption_still_requires_explicit_replay(
        self,
    ) -> None:
        original = migration.atomic_write

        def stop(path: Path, data: bytes, mode: int = 0o600) -> None:
            original(path, data, mode)
            if path == self.home / "runtime/dependency.json":
                raise OSError("injected after identity replacement")

        with mock.patch.object(migration, "atomic_write", side_effect=stop):
            with self.assertRaisesRegex(OSError, "injected"):
                self.run_upgrade()
        self.assertEqual(
            json.loads((self.home / "runtime/dependency.json").read_text()),
            dependency.identity(self.new),
        )
        with self.assertRaisesRegex(ValueError, "UPGRADE_PENDING"):
            dependency.ensure(self.root)
        with mock.patch.object(dependency, "download") as download:
            dependency.upgrade(self.root, self.previous)
            download.assert_not_called()
        dependency.ensure(self.root)

    def test_interrupted_rollback_replays_and_completed_upgrade_rejects_resurrected_file(
        self,
    ) -> None:
        self.run_upgrade()
        (self.home / "removed.txt").write_bytes(b"removed\n")
        with self.assertRaisesRegex(ValueError, "SOURCE_CHANGED"):
            self.run_upgrade()
        (self.home / "removed.txt").unlink()
        original = migration.atomic_write

        def stop(path: Path, data: bytes, mode: int = 0o600) -> None:
            original(path, data, mode)
            if path == self.home / "bootstrap.py":
                raise OSError("injected rollback interruption")

        with mock.patch.object(migration, "atomic_write", side_effect=stop):
            with self.assertRaisesRegex(OSError, "injected"):
                self.run_upgrade(rollback=True)
        with mock.patch.object(dependency, "download") as download:
            dependency.upgrade(self.root, self.previous, rollback=True)
            download.assert_not_called()
        self.assertFalse(dependency.verify(self.root, self.old))
        self.assertEqual(self.private_state(), self.private)

    @unittest.skipIf(
        os.name == "nt", "POSIX abrupt exit probe; Windows uses exception replay"
    )
    def test_process_death_retains_guard_and_allows_explicit_replay_after_owner_clear(
        self,
    ) -> None:
        archive_path = self.root / "release.zip"
        archive_path.write_bytes(self.archive)
        script = """
import os, sys
from pathlib import Path
from tools import infrastructure_dependency as dep, infrastructure_upgrade as migration
original = migration.atomic_write
def die(path, data, mode=0o600):
    original(path, data, mode)
    if path.name == 'bootstrap.py':
        os._exit(91)
migration.atomic_write = die
dep.upgrade(Path(sys.argv[1]), Path(sys.argv[2]))
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.root), str(self.previous)],
            cwd=Path(__file__).resolve().parents[1],
            env={"PATH": os.defpath, "DRP_INFRASTRUCTURE_ARCHIVE": str(archive_path)},
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 91, result.stderr.decode())
        with self.assertRaisesRegex(ValueError, "DEPENDENCY_BUSY"):
            dependency.upgrade(self.root, self.previous)
        # The subprocess has exited; owner recovery can now clear only its guards.
        (self.root / "runtime/dependencies/infrastructure.lock").rmdir()
        (self.home / "runtime/dependency-operation.lock").rmdir()
        with mock.patch.object(dependency, "download") as download:
            dependency.upgrade(self.root, self.previous)
            download.assert_not_called()
        self.assertFalse(dependency.verify(self.root))
        self.assertEqual(self.private_state(), self.private)


if __name__ == "__main__":
    unittest.main()
