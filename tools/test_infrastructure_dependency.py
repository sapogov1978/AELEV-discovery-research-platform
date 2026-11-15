"""Prove dependency integrity, repeatability and preservation of private state."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import infrastructure_dependency as dependency


def archive(entries: list[tuple[str, bytes]]) -> bytes:
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as stream:
        for name, data in entries:
            stream.writestr(name, data)
    return result.getvalue()


class DependencyTest(unittest.TestCase):
    def test_release_download_url_is_accepted_for_current_flat_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            value, content = self.fixture(root)
            value.update(
                schema_version=2,
                repository=dependency.REPOSITORY,
                version="1.0.0",
                archive_url=(
                    "https://github.com/sapogov1978/AELEV-platform-infrastructure/"
                    "releases/download/v1.0.0/"
                    "AELEV-platform-infrastructure-1.0.0.zip"
                ),
                excluded_roots=[".codex", "graphify-out"],
                files={
                    "compose.yml": {
                        "sha256": dependency.digest(b"services: {}\n"),
                        "text": True,
                    }
                },
            )
            value["archive_sha256"] = dependency.digest(content)
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = content
            response.__exit__.return_value = False
            opener = mock.MagicMock()
            opener.open.return_value = response
            with mock.patch.object(
                urllib.request, "build_opener", return_value=opener
            ):
                self.assertEqual(dependency.download(value), content)

    def test_flat_release_installs_without_an_extra_source_prefix(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            value, _ = self.fixture(root)
            name = "kafka/compose.yml"
            data = b"services: {}\n"
            value.update(
                schema_version=2,
                repository=dependency.REPOSITORY,
                excluded_roots=[".codex", "graphify-out"],
                files={name: {"sha256": dependency.digest(data), "text": True}},
            )
            content = archive([(name, data)])
            value["archive_sha256"] = dependency.digest(content)
            (root / "dependencies/infrastructure.lock.json").write_text(
                json.dumps(value)
            )
            with mock.patch.object(dependency, "download", return_value=content):
                installation = dependency.ensure(root)
            self.assertEqual((installation / "kafka/compose.yml").read_bytes(), data)
            self.assertFalse((installation / "services").exists())
            self.assertFalse(dependency.verify(root))

    def test_private_repository_rename_keeps_auth_only_on_same_api_origin(self) -> None:
        request = urllib.request.Request(
            "https://api.github.com/repos/old/releases/assets/1",
            headers={"Authorization": "Bearer fixture"},
        )
        redirect = dependency.PrivateRedirect()
        same = redirect.redirect_request(
            request,
            None,
            302,
            "rename",
            {},
            "https://api.github.com/repositories/1/releases/assets/1",
        )
        cross = redirect.redirect_request(
            request,
            None,
            302,
            "asset",
            {},
            "https://release-assets.githubusercontent.com/example",
        )
        self.assertEqual(same.get_header("Authorization"), "Bearer fixture")
        self.assertIsNone(cross.get_header("Authorization"))

    def fixture(self, root: Path) -> tuple[dict, bytes]:
        name = "services/infrastructure/compose.yml"
        data = b"services: {}\n"
        value = {
            "schema_version": 1,
            "repository": "sapogov1978/platform-infrastructure",
            "version": "example",
            "source_commit": "0" * 40,
            "archive_url": "https://api.github.com/repos/sapogov1978/platform-infrastructure/releases/assets/1",
            "files": {name: {"sha256": dependency.digest(data), "text": True}},
        }
        content = archive([(name, data)])
        value["archive_sha256"] = dependency.digest(content)
        (root / "dependencies").mkdir()
        (root / "dependencies/infrastructure.lock.json").write_text(json.dumps(value))
        return value, content

    def test_repeat_uses_existing_sources_and_preserves_secrets(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            _, content = self.fixture(root)
            with mock.patch.object(
                dependency, "download", return_value=content
            ) as download:
                home = dependency.ensure(root)
                secret = home / "secrets/local-password"
                secret.parent.mkdir()
                secret.write_text("local-state")
                dependency.ensure(root)
            download.assert_called_once()
            self.assertEqual(secret.read_text(), "local-state")

    def test_changed_source_is_never_overwritten_or_downloaded(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            _, content = self.fixture(root)
            with mock.patch.object(dependency, "download", return_value=content):
                home = dependency.ensure(root)
            (home / "compose.yml").write_text("operator change")
            with mock.patch.object(dependency, "download") as download:
                with self.assertRaisesRegex(ValueError, "LOCAL_SOURCE_CHANGED"):
                    dependency.ensure(root)
            download.assert_not_called()
            self.assertEqual((home / "compose.yml").read_text(), "operator change")

    def test_whole_archive_digest_is_checked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            value, _ = self.fixture(root)
            path = root / "tampered.zip"
            path.write_bytes(b"changed")
            with mock.patch.dict(os.environ, {"DRP_INFRASTRUCTURE_ARCHIVE": str(path)}):
                with self.assertRaisesRegex(ValueError, "DIGEST_MISMATCH"):
                    dependency.download(value)

    def test_extra_traversal_and_changed_members_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            value, content = self.fixture(Path(temporary).resolve())
            valid = [("services/infrastructure/compose.yml", b"services: {}\n")]
            for entries in (
                [*valid, ("../escape", b"unexpected")],
                [*valid, ("services/infrastructure/secrets/key", b"unexpected")],
                [("services/infrastructure/compose.yml", b"changed")],
                [],
            ):
                with self.subTest(entries=entries), self.assertRaises(ValueError):
                    dependency.unpack(archive(entries), value)
            self.assertEqual(len(dependency.unpack(content, value)), 1)

    def test_shared_installation_with_another_release_is_not_adopted(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            _, content = self.fixture(root)
            with mock.patch.object(dependency, "download", return_value=content):
                home = dependency.ensure(root)
            marker = home / "runtime/dependency.json"
            value = json.loads(marker.read_text())
            value["version"] = "another-release"
            marker.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, "EXPLICIT_MIGRATION"):
                dependency.ensure(root)

    def test_release_mismatch_is_rejected_before_writing_or_download(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            value, content = self.fixture(root)
            with mock.patch.object(dependency, "download", return_value=content):
                home = dependency.ensure(root)
            value["version"] = "next"
            value["source_commit"] = "1" * 40
            (root / "dependencies/infrastructure.lock.json").write_text(
                json.dumps(value)
            )
            before = sorted(path.relative_to(home) for path in home.rglob("*"))
            with mock.patch.object(dependency, "download") as download:
                with self.assertRaisesRegex(ValueError, "EXPLICIT_MIGRATION"):
                    dependency.ensure(root)
            download.assert_not_called()
            self.assertEqual(
                sorted(path.relative_to(home) for path in home.rglob("*")), before
            )

    def test_busy_dependency_is_not_reentered(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            root = Path(temporary).resolve()
            self.fixture(root)
            guard = root / "runtime/dependencies/infrastructure.lock"
            guard.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "DEPENDENCY_BUSY"):
                dependency.ensure(root)
            self.assertTrue(guard.is_dir())


if __name__ == "__main__":
    unittest.main()
