"""Verify the exact released publisher probe distributed by each owner."""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OWNERS = {
    "zone-ingestion": "AELEV_ZIS",
    "base-screening": "AELEV_BSS",
    "advance-screening": "AELEV_ASC",
}
DIGEST = "6137c8f99afcbf317f9313b4ea739490564c8fe3a68892a811d323b0e29fb61b"


class PublisherHealthTest(unittest.TestCase):
    def test_every_owner_distributes_the_released_light_probe(self) -> None:
        for owner, prefix in OWNERS.items():
            with self.subTest(owner=owner):
                root = ROOT / owner
                wheel = root / "vendor/aelev_platform_ui_client-1.1.1-py3-none-any.whl"
                self.assertEqual(hashlib.sha256(wheel.read_bytes()).hexdigest(), DIGEST)
                recipe = root / "compose.yml"
                if owner == "advance-screening":
                    self.assertIn(
                        "${AELEV_ASC_DEPLOYMENT_COMPOSE_FILE:-./compose.source.yml}",
                        recipe.read_text(),
                    )
                    recipe = root / "compose.source.yml"
                self.assertIn(
                    "test: [CMD, python, -S, /opt/aelev/publisher-health.py, "
                    + prefix
                    + "_PRESENTATION_]",
                    recipe.read_text().replace('"', ""),
                )
                self.assertIn(
                    "aelev_platform_ui_client/health.py ./publisher-health.py",
                    (root / "Dockerfile").read_text(),
                )
                self.assertIn(wheel.name, (root / "pyproject.toml").read_text())

    def test_probe_rejects_missing_stale_future_wrong_owner_and_corrupt_state(
        self,
    ) -> None:
        wheel = (
            ROOT
            / "base-screening/vendor/aelev_platform_ui_client-1.1.1-py3-none-any.whl"
        )
        with tempfile.TemporaryDirectory(prefix="aelev-publisher-health-") as temporary:
            root = Path(temporary)
            with zipfile.ZipFile(wheel) as archive:
                source = archive.read("aelev_platform_ui_client/health.py")
            script = root / "probe.py"
            script.write_bytes(source)
            spec = importlib.util.spec_from_file_location(
                "released_health_probe", script
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            state = root / "state.sqlite"
            with self.assertRaises(sqlite3.Error):
                module.check(state, "owner", 120)
            self.assertFalse(state.exists())
            with sqlite3.connect(state) as db:
                db.execute(
                    "CREATE TABLE state("
                    "id INTEGER PRIMARY KEY, module TEXT, heartbeat REAL)"
                )
                db.execute("INSERT INTO state VALUES(1, 'owner', ?)", (time.time(),))
            before = state.read_bytes()
            module.check(state, "owner", 120)
            self.assertEqual(state.read_bytes(), before)
            with self.assertRaises(ValueError):
                module.check(state, "another-owner", 120)
            for age in (121, -10):
                with (
                    self.subTest(age=age),
                    patch.object(module.time, "time", return_value=time.time() + age),
                    self.assertRaises(RuntimeError),
                ):
                    module.check(state, "owner", 120)
            state.write_bytes(b"not a database")
            with self.assertRaises(sqlite3.Error):
                module.check(state, "owner", 120)


if __name__ == "__main__":
    unittest.main()
