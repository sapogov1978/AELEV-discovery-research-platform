"""Owner backup identity/secret boundaries; no database or Docker operations."""

from __future__ import annotations

import hashlib
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urlencode

SERVICE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SERVICE / "deployment"))
sys.path.insert(0, str(SERVICE / "host-runtime"))

import asc_host_install as installer  # noqa: E402
import backup  # noqa: E402


class BackupTest(unittest.TestCase):
    def fixture(self, directory: str):
        root = Path(directory)
        own = root / "secrets/database"
        own.mkdir(parents=True)
        password = secrets.token_urlsafe(24)
        for name in ("ca.crt", "client.crt", "client.key"):
            (own / name).touch()
        query = {
            "host": ["node-a.invalid:15432", "node-b.invalid:25432"],
            "sslmode": "verify-full",
            "target_session_attrs": "read-write",
            "sslrootcert": "/run/secrets/database/ca.crt",
            "sslcert": "/run/secrets/database/client.crt",
            "sslkey": "/run/secrets/database/client.key",
        }
        url = (
            "postgresql+psycopg://advance_screening:"
            + quote(password, safe="")
            + "@/advance_screening?"
            + urlencode(query, doseq=True)
        )
        (own / "url").write_text(url)
        return root, own, password

    def test_multihost_tls_and_password_stay_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            _, own, password = self.fixture(directory)
            environment, pgpass = backup.connection(own)
            self.assertEqual(environment["PGHOST"], "node-a.invalid,node-b.invalid")
            self.assertEqual(environment["PGPORT"], "15432,25432")
            self.assertEqual(environment["PGSSLMODE"], "verify-full")
            self.assertNotIn("PGPASSWORD", environment)
            self.assertNotIn(password, repr(environment))
            self.assertIn(password, pgpass)

    def test_foreign_or_unverified_database_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            _, own, _ = self.fixture(directory)
            original = (own / "url").read_text()
            for invalid in (
                original.replace("advance_screening", "foreign"),
                original.replace("verify-full", "require"),
            ):
                (own / "url").write_text(invalid)
                with self.assertRaisesRegex(ValueError, "OWN_VERIFIED_DATABASE"):
                    backup.connection(own)

    def test_generated_pgpass_is_private_removed_and_absent_from_command(self):
        with tempfile.TemporaryDirectory() as directory:
            root, own, password = self.fixture(directory)
            destination = root / "models/database-backups/test/before.dump"

            def child(arguments, **kwargs):
                self.assertNotIn(password, repr(arguments))
                self.assertNotIn(password, repr(kwargs["env"]))
                mounts = [
                    arg for arg in arguments if "target=/run/backup-password" in arg
                ]
                native = (
                    Path(mounts[0].split("source=", 1)[1].split(",", 1)[0]) / "pgpass"
                )
                self.assertEqual(native.stat().st_mode & 0o777, 0o600)
                destination.write_bytes(b"software-only dump")

            with (
                patch.object(backup, "SERVICE", root),
                patch.object(installer, "docker_context", return_value="local-test"),
                patch.object(backup.subprocess, "run", side_effect=child),
            ):
                report = backup.dump(own, destination, "isolated-test")
            self.assertEqual(
                report["sha256"], hashlib.sha256(b"software-only dump").hexdigest()
            )
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            self.assertFalse(list(destination.parent.glob(".asc-pgpass-*")))
            with self.assertRaisesRegex(ValueError, "TARGET_INVALID"):
                backup.dump(own, destination, "isolated-test")

    def test_symlinked_parent_cannot_redirect_backup_or_chmod(self):
        with tempfile.TemporaryDirectory() as directory:
            root, own, _ = self.fixture(directory)
            external = root / "outside-backups"
            external.mkdir(mode=0o755)
            (root / "models").mkdir()
            (root / "models/database-backups").symlink_to(
                external, target_is_directory=True
            )
            with (
                patch.object(backup, "SERVICE", root),
                patch.object(installer, "docker_context") as docker,
                self.assertRaisesRegex(ValueError, "TARGET_INVALID"),
            ):
                backup.dump(
                    own, root / "models/database-backups/test.dump", "isolated-test"
                )
            docker.assert_not_called()
            self.assertEqual(external.stat().st_mode & 0o777, 0o755)
            self.assertFalse(list(external.iterdir()))


if __name__ == "__main__":
    unittest.main()
