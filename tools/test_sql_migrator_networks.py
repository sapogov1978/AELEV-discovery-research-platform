"""Render real recipes to prove SQL tasks have no broker network dependency."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI required")
class SqlMigratorNetworksTest(unittest.TestCase):
    def test_only_sql_network_is_required_by_each_affected_migrator(self) -> None:
        for owner, group, prefix in (
            ("policy-management", "research-management", "PMS"),
            ("discovery-scope", "research-management", "DSC"),
            ("deep-screening", "discovery-engine", "DSS"),
        ):
            with self.subTest(owner=owner), tempfile.TemporaryDirectory() as directory:
                source = ROOT / "services" / group / owner
                environment = Path(directory) / "owner.env"
                text = (source / ".env.example").read_text()
                text += f"\nAELEV_{prefix}_DATABASE_CLIENT_SECRET_ROOT=./secrets/database\nAELEV_{prefix}_DATABASE_NETWORK_SUBNET=10.230.0.0/24\n"
                environment.write_text(text)
                environment.chmod(0o600)
                command = [
                    "docker",
                    "compose",
                    "--env-file",
                    str(environment),
                    "--profile",
                    "*",
                    "-f",
                    str(source / "compose.yml"),
                ]
                if group == "research-management":
                    command += [
                        "-f",
                        str(source / "deployment/compose.database-network.yml"),
                    ]
                result = subprocess.run(
                    command + ["config", "--format", "json"],
                    env={
                        k: v
                        for k, v in os.environ.items()
                        if not k.startswith(("AELEV_", "COMPOSE_", "VITE_"))
                    },
                    text=True,
                    capture_output=True,
                    check=True,
                    timeout=30,
                )
                model = json.loads(result.stdout)
                migrator = model["services"][owner + "-migrator"]
                expected = owner + (
                    "-database-network"
                    if group == "research-management"
                    else "-database"
                )
                self.assertEqual(set(migrator["networks"]), {expected})


if __name__ == "__main__":
    unittest.main()
