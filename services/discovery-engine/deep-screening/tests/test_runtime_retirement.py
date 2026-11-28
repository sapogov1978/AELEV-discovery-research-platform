"""Runtime exposes only exact owner-local roles and never revives retired code."""

import os
import subprocess
import sys
import unittest
from pathlib import Path


class RuntimeRetirementTests(unittest.TestCase):
    def test_invalid_role_does_not_require_application_dependencies(self) -> None:
        source = Path(__file__).resolve().parents[1] / "src"
        result = subprocess.run(
            [sys.executable, "-S", "-m", "deep_screening.runtime", "unknown"],
            env={**os.environ, "PYTHONPATH": str(source)},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("DSS_RUNTIME_ROLE_INVALID", result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_unknown_and_retired_roles_exit_without_loading_foreign_code(self) -> None:
        source = Path(__file__).resolve().parents[1] / "src"
        for role in (
            "migrate",
            "delivery",
            "source-research",
            "minilm",
            "model-module",
        ):
            result = subprocess.run(
                [sys.executable, "-m", "deep_screening.runtime", role],
                env={**os.environ, "PYTHONPATH": str(source)},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 2, (role, result.stderr))
            self.assertIn("DSS_RUNTIME_ROLE_INVALID", result.stderr)
            self.assertNotIn("ModuleNotFoundError", result.stderr)
            self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
