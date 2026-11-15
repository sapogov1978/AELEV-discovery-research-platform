"""Owned SDK artifacts are pinned independently of a materialized provider."""

from __future__ import annotations

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_supply_chain


class SupplyChainScopeTests(unittest.TestCase):
    def fixture(self, root: Path) -> Path:
        owner = root / "services/fixture-owner"
        (owner / "vendor").mkdir(parents=True)
        wheel = check_supply_chain.PLATFORM_UI_CLIENT_WHEEL
        artifact = (
            Path(__file__).resolve().parents[1]
            / "services/research-management/discovery-scope/vendor"
            / wheel
        )
        target = owner / "vendor" / wheel
        shutil.copyfile(artifact, target)
        (owner / "pyproject.toml").write_text(
            'aelev-platform-ui-client = {path = "vendor/' + wheel + '"}\n'
        )
        return target

    def check(self, root: Path) -> tuple[int, str]:
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["check_supply_chain", str(root)]),
            contextlib.redirect_stdout(output),
        ):
            status = check_supply_chain.main()
        return status, output.getvalue()

    def test_materialized_provider_does_not_become_an_owned_sdk_consumer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            dependency = root / "services/infrastructure/provider"
            dependency.mkdir(parents=True)
            (dependency / "pyproject.toml").write_text(
                'client = {path = "vendor/aelev_platform_ui_client-1.1.1-py3-none-any.whl"}\n'
            )
            self.assertEqual(self.check(root)[0], 0)

    def test_changed_owned_wheel_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = self.fixture(root)
            artifact.write_bytes(b"X" + artifact.read_bytes()[1:])
            status, output = self.check(root)
            self.assertEqual(status, 1)
            self.assertIn("artifact digest", output)

    def test_old_sdk_in_an_owned_service_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            owner = root / "services/another-owner"
            owner.mkdir()
            (owner / "pyproject.toml").write_text(
                'client = {path = "vendor/aelev_platform_ui_client-1.1.1-py3-none-any.whl"}\n'
            )
            self.assertEqual(self.check(root)[0], 1)


if __name__ == "__main__":
    unittest.main()
