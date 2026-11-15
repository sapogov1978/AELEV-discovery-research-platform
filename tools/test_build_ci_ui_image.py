"""Check the CI build invocation against every owner's Dockerfile inputs."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import build_ci_ui_image
from ci_inventory import load


class UiImageInputsTests(unittest.TestCase):
    def test_ci_supplies_every_required_owner_build_argument(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for suite in load(root)["ui"]:
            with self.subTest(suite=suite):
                with (
                    patch.object(
                        sys, "argv", ["build_ci_ui_image", suite, "--tag", "ci"]
                    ),
                    patch.object(build_ci_ui_image.subprocess, "run") as run,
                ):
                    self.assertEqual(build_ci_ui_image.main(), 0)
                run.assert_called_once()
                command = run.call_args.args[0]
                self.assertEqual(command[-1], str(root / suite))
                supplied = {
                    command[index + 1].partition("=")[0]: command[index + 1].partition(
                        "="
                    )[2]
                    for index, argument in enumerate(command)
                    if argument == "--build-arg"
                }
                required = {
                    line.split()[1]
                    for line in (root / suite / "Dockerfile").read_text().splitlines()
                    if line.startswith("ARG ") and "=" not in line
                }
                self.assertTrue(required)
                self.assertFalse(required - supplied.keys())
                for name in required:
                    self.assertTrue(supplied[name], name)
                self.assertEqual(run.call_args.kwargs, {"check": True, "timeout": 900})


if __name__ == "__main__":
    unittest.main()
