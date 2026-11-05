"""A checkout already contains its only model entry; no builder is required."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from model_station_installer.checkout import prepare
from model_station_installer.installer import verify


class CheckoutPreparationTest(unittest.TestCase):
    def fixture(self, repository: Path) -> tuple[Path, Path]:
        root = repository / "models/Neutral-Model"
        (root / "_files").mkdir(parents=True)
        runtime = root / "_files/python/amd64"
        runtime.mkdir(parents=True)
        (runtime / "python313._pth").write_text("python313.zip\n.\n")
        source = (
            repository
            / "services/infrastructure/translator-service/translator.lock.json"
        )
        source.parent.mkdir(parents=True)
        source.write_bytes(b'{"model":"Example/Neutral-Model"}\r\n')
        descriptor = {
            "owner": "translator",
            "model_name": "Neutral-Model",
            "service_root": "services/infrastructure/translator-service",
            "source_files": {
                source.relative_to(repository).as_posix(): {
                    "sha256": hashlib.sha256(
                        source.read_bytes().replace(b"\r\n", b"\n")
                    ).hexdigest(),
                    "text": True,
                }
            },
        }
        (root / "_files/model.json").write_text(json.dumps(descriptor))
        (root / "Install.cmd").write_text("@echo off\n")
        (source.parent / ".env").write_text("PRIVATE_LOCAL_STATE=not-for-copying\n")
        return root, source

    def test_copy_uses_pinned_inventory_and_accepts_windows_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary).resolve()
            root, source = self.fixture(repository)
            prepare(root, repository)
            self.assertEqual(
                (root / "_files/payload/service/translator.lock.json").read_bytes(),
                source.read_bytes().replace(b"\r\n", b"\n"),
            )
            self.assertFalse((root / "_files/payload/service/.env").exists())
            self.assertEqual(verify(root)["source_kind"], "PINNED_CHECKOUT")

    def test_changed_source_fails_without_creating_installation_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary).resolve()
            root, source = self.fixture(repository)
            source.write_text("changed")
            with self.assertRaisesRegex(ValueError, "SOURCE_CHANGED"):
                prepare(root, repository)
            self.assertFalse((root / "_files/package.json").exists())

    def test_external_model_source_is_complete_without_provider_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary).resolve()
            root, source = self.fixture(repository)
            descriptor_path = root / "_files/model.json"
            descriptor = json.loads(descriptor_path.read_text())
            bundle = root / "_files/source.zip"
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr(
                    source.relative_to(repository).as_posix(),
                    source.read_bytes().replace(b"\r\n", b"\n"),
                )
            descriptor["source_bundle"] = {
                "path": "_files/source.zip",
                "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
            }
            descriptor_path.write_text(json.dumps(descriptor))
            source.unlink()
            prepare(root, repository)
            self.assertTrue(
                (root / "_files/payload/service/translator.lock.json").is_file()
            )
            verify(root)

    def test_repeated_preparation_preserves_existing_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary).resolve()
            root, source = self.fixture(repository)
            prepare(root, repository)
            state = root / "_files/state"
            state.mkdir()
            journal = state / "installation.json"
            journal.write_text('{"phase":"START_UNCONFIRMED"}')
            before = (root / "_files/package.json").read_bytes()
            source.write_text("later checkout changed")
            prepare(root, repository)
            self.assertEqual((root / "_files/package.json").read_bytes(), before)
            self.assertEqual(journal.read_text(), '{"phase":"START_UNCONFIRMED"}')


@unittest.skipUnless(os.name == "nt", "requires Windows")
class WindowsCleanCheckoutTest(unittest.TestCase):
    def test_repository_entries_work_without_git_or_python_on_path(self) -> None:
        repository = Path(__file__).resolve().parents[1]
        archive = subprocess.check_output(
            [
                "git",
                "archive",
                "HEAD",
                "models",
                "tools/model_station_installer/installer.py",
                "services/discovery-engine/advance-screening",
                "services/discovery-engine/deep-screening",
            ],
            cwd=repository,
        )
        with tempfile.TemporaryDirectory(
            prefix="Models fresh clone & тест "
        ) as temporary:
            root = Path(temporary).resolve()
            with tarfile.open(fileobj=io.BytesIO(archive)) as stream:
                stream.extractall(root, filter="data")
            entries = sorted((root / "models").glob("*/Install.cmd"))
            self.assertEqual(len(entries), 3)
            self.assertFalse((root / ".git").exists())
            system = Path(os.environ["SYSTEMROOT"])
            environment = {
                **os.environ,
                "PATH": os.pathsep.join(
                    map(
                        str,
                        (
                            system / "System32",
                            system,
                            system / "System32/WindowsPowerShell/v1.0",
                        ),
                    )
                ),
            }
            for entry in entries:
                with self.subTest(model=entry.parent.name):
                    self.assertFalse((entry.parent / "_files/python").exists())
                    command = f'cmd.exe /d /s /c ""{entry}""'
                    for _ in range(2):
                        result = subprocess.run(
                            command,
                            input=b"",
                            capture_output=True,
                            timeout=180,
                            env=environment,
                            check=False,
                        )
                        output = result.stdout.decode("utf-8", errors="replace")
                        self.assertEqual(
                            result.returncode,
                            2,
                            output + result.stderr.decode("utf-8", errors="replace"),
                        )
                        self.assertIn(entry.parent.name, output)
                        self.assertIn("не подключён", output)
                        for internal in (
                            "Переводчик",
                            "Продвинутый отсев",
                            "Глубокий скрининг",
                            "translator",
                            "screening",
                        ):
                            self.assertNotIn(internal, output)
                    self.assertTrue(
                        (entry.parent / "_files/python/amd64/python.exe").is_file()
                    )
                    verify(entry.parent)


if __name__ == "__main__":
    unittest.main()
