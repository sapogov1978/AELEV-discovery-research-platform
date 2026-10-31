"""Client export uses the owner's trusted group, not relaxed native secrets."""

import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_client_export as exporter  # noqa: E402


class ExportTests(unittest.TestCase):
    def test_only_client_key_and_safe_metadata_are_exported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            native = artifacts.owner_root(Path(directory) / "native")
            key = native / "api.key"
            key.write_bytes(secrets.token_bytes(48))
            key.chmod(0o600)
            artifacts.save(native / "connection.json", {"owner": "advance-screening"})
            client = Path(directory) / "client"
            config = {
                "owner": "advance-screening",
                "api_key": str(key),
                "client_directory": str(client),
                "client_group": os.getgid() if os.name != "nt" else None,
                "model_digest": "model",
                "binary_digest": "engine",
                "binary": "/not/exported",
                "model": "/not/exported",
            }
            exporter.prepare(config, native)
            self.assertEqual((client / "api.key").read_bytes(), key.read_bytes())
            self.assertEqual(
                set(json.loads((client / "config.json").read_text())),
                {"owner", "model_digest", "binary_digest"},
            )
            if os.name != "nt":
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)
                self.assertEqual((client / "api.key").stat().st_mode & 0o777, 0o640)
                self.assertEqual(client.stat().st_mode & 0o777, 0o750)
            exporter.publish_status(config, {"state": "BLOCKED_MEMORY"})
            exporter.publish_status(config, {"state": "READY"})
            self.assertEqual(
                json.loads((client / "status.json").read_text())["state"], "READY"
            )
            exporter.prepare(config, native)

    def test_foreign_directory_is_not_used_for_client_export(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "unowned.txt").touch()
            with self.assertRaisesRegex(ValueError, "FOREIGN_INSTALL"):
                exporter.prepare({"client_directory": str(root)}, root / "native")


if __name__ == "__main__":
    unittest.main()
