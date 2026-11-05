"""Single-entry installation, interrupted starts and Windows folder layout."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout

from build_windows_model_installers import runtime_files, write_zip
from model_station_installer import installer


def seal(root: Path, owner: str = "translator") -> None:
    service = root / "_files/payload/service"
    service.mkdir(parents=True, exist_ok=True)
    lock = service / "translator.lock.json"
    if not lock.exists():
        lock.write_text('{"model":"Synthetic/Neutral-Model"}')
    manifest = {
        "kind": "WINDOWS_MODEL_STATION_INSTALLER",
        "owner": owner,
        "files": {
            path.relative_to(root).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in root.rglob("*")
            if path.is_file()
            and "state" not in path.relative_to(root).parts
            and path.name != "package.json"
        },
    }
    (root / "_files/package.json").write_text(json.dumps(manifest), encoding="utf-8")


class InstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="DRP папка & test ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / "_files/connection").mkdir(parents=True)
        (self.root / "_files/state").mkdir()
        self.env = self.root / "_files/connection/compute.env"
        self.env.write_text("OWNER=translator\n", encoding="utf-8")
        seal(self.root)

    def test_unconfigured_installer_never_contacts_docker(self) -> None:
        self.env.unlink()
        seal(self.root)
        calls = []
        with self.assertRaisesRegex(installer.InstallError, "не подключён"):
            installer.install(self.root, lambda *args: calls.append(args))
        self.assertEqual(calls, [])

    def test_preparation_start_and_status_are_automatic_and_repeat_only_observes(
        self,
    ) -> None:
        calls = []

        def run(arguments, directory):
            calls.append(arguments)

        visible = io.StringIO()
        with redirect_stdout(visible):
            self.assertEqual(installer.install(self.root, run), "PROCESSES_INSTALLED")
        self.assertIn("Neutral-Model", visible.getvalue())
        for internal in (
            "Переводчик",
            "Продвинутый отсев",
            "Глубокий скрининг",
            "translator",
            "screening",
        ):
            self.assertNotIn(internal, visible.getvalue())
        self.assertEqual(
            [arguments[2] for arguments in calls],
            ["doctor", "prepare", "start", "status"],
        )
        self.assertNotIn("RESUME", str(calls))
        calls.clear()
        installer.install(self.root, run)
        self.assertEqual([arguments[2] for arguments in calls], ["status"])

    def test_unknown_start_and_failed_post_start_status_never_restart(self) -> None:
        for failure in ("start", "status"):
            with self.subTest(failure=failure):
                state = self.root / "_files/state/installation.json"
                state.unlink(missing_ok=True)

                def failing(arguments, directory):
                    if arguments[2] == failure:
                        raise installer.InstallError("uncertain")

                with self.assertRaises(installer.InstallError):
                    installer.install(self.root, failing)
                self.assertEqual(
                    json.loads(state.read_text())["phase"], "START_UNCONFIRMED"
                )
                calls = []
                installer.install(self.root, lambda args, cwd: calls.append(args[2]))
                self.assertEqual(calls, ["status"])

    def test_tampered_payload_is_rejected_before_actions(self) -> None:
        self.env.write_text("CHANGED=true\n", encoding="utf-8")
        with self.assertRaisesRegex(installer.InstallError, "изменены"):
            installer.install(self.root, lambda *args: self.fail("must not execute"))

    def test_secret_directories_are_resolved_without_operator_editing(self) -> None:
        (self.root / "_files/connection/database").mkdir()
        self.env.write_text(
            "AELEV_INFRASTRUCTURE_TRANSLATOR_DATABASE_SECRET_ROOT=./database\n",
            encoding="utf-8",
        )
        target = installer.configured_env(self.root, self.env)
        self.assertIn(str((self.env.parent / "database").resolve()), target.read_text())
        self.assertEqual(
            self.env.read_text(),
            "AELEV_INFRASTRUCTURE_TRANSLATOR_DATABASE_SECRET_ROOT=./database\n",
        )

    def test_undeployed_local_deep_release_is_blocked(self) -> None:
        self.env.write_text(
            "AELEV_DSS_COMPUTE_MODE = LOCAL_RELEASE\n", encoding="utf-8"
        )
        service = self.root / "_files/payload/service"
        service.mkdir(parents=True, exist_ok=True)
        (service / "model-selection.json").write_text(
            '{"provider_contract":{"admitted_release_digest":null}}'
        )
        with self.assertRaisesRegex(installer.InstallError, "ещё не подготовлен"):
            installer.commands(self.root, "deep-screening")

    def test_advance_uses_issued_backend_and_never_control_deploy(self) -> None:
        request = self.root / "_files/connection/compute-request.json"
        request.write_text(
            '{"owner":"advance-screening","plan":{"compute":{"backend":"cpu"}}}'
        )
        plan = installer.commands(self.root, "advance-screening")
        self.assertEqual(len(plan), 3)
        self.assertIn("--no-start", plan[1][1])
        self.assertNotIn("--no-start", plan[2][1])
        self.assertNotIn("control-deploy", str(plan))
        self.assertNotIn("RESUME", str(plan))


class DistributionTest(unittest.TestCase):
    def test_zip_has_one_visible_entry_and_hidden_internal_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "DRP-Translator"
            (folder / "_files").mkdir(parents=True)
            (folder / "Установить.cmd").write_text("@echo off\n")
            (folder / "_files/installer.py").write_text("pass\n")
            archive = root / "installer.zip"
            write_zip(folder, archive)
            with zipfile.ZipFile(archive) as stream:
                self.assertEqual(
                    stream.getinfo("DRP-Translator/_files/").external_attr & 0x12, 0x12
                )
                visible = [
                    item.filename
                    for item in stream.infolist()
                    if not item.external_attr & 0x02
                ]
                self.assertEqual(visible, ["DRP-Translator/Установить.cmd"])

    def test_embedded_python_uses_only_owner_script_import_directory(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name in (
                "python.exe",
                "python313.dll",
                "python313.zip",
                "python313._pth",
            ):
                archive.writestr(name, b"input")
        files = runtime_files(buffer.getvalue(), "service", "advance-screening")
        self.assertEqual(
            files["python313._pth"],
            b"python313.zip\n.\n../../payload/service/host-runtime\n",
        )


@unittest.skipUnless(os.name == "nt", "requires Windows")
class WindowsNativeTest(unittest.TestCase):
    def test_acl_drift_is_rejected_without_repair(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "_files/connection").mkdir(parents=True)
            (root / "_files/state").mkdir()
            profile = root / "_files/connection/compute.env"
            profile.write_text("SYNTHETIC=true\n")
            original = subprocess.run

            def observed(*args, **kwargs):
                result = original(*args, **kwargs)
                # Only this empty synthetic fixture is diagnosed; production
                # installer output and credentials remain undisclosed.
                self.assertEqual(
                    result.returncode,
                    0,
                    result.stderr.decode("utf-8", errors="replace"),
                )
                return result

            with patch.object(installer.subprocess, "run", side_effect=observed):
                installer.private_connection(root)
            subprocess.run(
                ["icacls.exe", str(profile), "/grant", "*S-1-1-0:(R)"],
                capture_output=True,
                check=True,
            )
            with self.assertRaises(installer.InstallError):
                installer.private_connection(root)

    def test_exclusive_lock_prevents_two_installers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "_files").mkdir()
            with installer.exclusive_installation(root):
                with self.assertRaises(installer.InstallError):
                    with installer.exclusive_installation(root):
                        self.fail("second instance admitted")

    def test_shipped_python_and_double_click_entry_without_system_python(self) -> None:
        output = os.environ.get("DRP_WINDOWS_INSTALLERS")
        if not output:
            self.skipTest("set DRP_WINDOWS_INSTALLERS to generated operator folders")
        for folder in Path(output).iterdir():
            if not folder.is_dir():
                continue
            with self.subTest(folder=folder.name):
                embedded = folder / "_files/python/amd64/python.exe"
                service = folder / "_files/payload/service"
                entry = (
                    (service / "host-runtime/asc_host_container_compute.py")
                    if json.loads((folder / "_files/package.json").read_text())["owner"]
                    == "advance-screening"
                    else (service / "compute-runtime/station.py")
                )
                help_result = subprocess.run(
                    [str(embedded), "-I", str(entry), "--help"],
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(
                    help_result.returncode,
                    0,
                    help_result.stderr.decode("utf-8", errors="replace"),
                )
                result = subprocess.run(
                    [
                        str(embedded),
                        "-I",
                        str(folder / "_files/installer.py"),
                        str(folder),
                    ],
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    2,
                    result.stdout.decode("utf-8", errors="replace"),
                )
                self.assertIn("не подключён", result.stdout.decode("utf-8"))
                command = f'cmd.exe /d /s /c ""{folder / "Установить.cmd"}""'
                result = subprocess.run(
                    command,
                    input=b"",
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("не подключён", result.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
