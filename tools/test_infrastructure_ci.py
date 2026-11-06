"""The private transport must reproduce canonical bytes under Windows Git defaults."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import prepare_infrastructure_ci as transport


class InfrastructureTransportTest(unittest.TestCase):
    def test_autocrlf_and_trimmed_secret_do_not_change_the_release(self) -> None:
        self.check_release(1)

    def test_flat_release_excludes_development_graph_under_autocrlf(self) -> None:
        self.check_release(2)

    def check_release(self, schema: int) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            upstream = directory / "upstream"
            upstream.mkdir()
            subprocess.run(
                ["git", "init", str(upstream)], capture_output=True, check=True
            )
            name = "services/infrastructure/fixture.py" if schema == 1 else "fixture.py"
            data = b"ready = True\n"
            path = upstream / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if schema == 2:
                graph = upstream / "graphify-out/graph.json"
                graph.parent.mkdir()
                graph.write_text("{}\n")
                skill = upstream / ".codex/skills/example.md"
                skill.parent.mkdir(parents=True)
                skill.write_text("Development-only material\n")
            subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(upstream),
                    "-c",
                    "user.name=sapogov1978",
                    "-c",
                    "user.email=60944481+sapogov1978@users.noreply.github.com",
                    "commit",
                    "-m",
                    "fixture",
                ],
                capture_output=True,
                check=True,
            )
            revision = subprocess.check_output(
                ["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True
            ).strip()
            expected = io.BytesIO()
            with zipfile.ZipFile(expected, "w") as archive:
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(info, data)
            lock = {
                "schema_version": schema,
                "excluded_roots": [".codex", "graphify-out"] if schema == 2 else [],
                "source_commit": revision,
                "archive_sha256": hashlib.sha256(expected.getvalue()).hexdigest(),
                "files": {
                    name: {"sha256": hashlib.sha256(data).hexdigest(), "text": True}
                },
            }
            real_run = subprocess.run

            def local_fetch(command, *arguments, **options):
                command = [
                    upstream.as_uri()
                    if item
                    == "git@github.com:" + transport.dependency.REPOSITORY + ".git"
                    else item
                    for item in command
                ]
                return real_run(command, *arguments, **options)

            target = directory / "transport"
            target.mkdir()
            with (
                mock.patch.object(transport.dependency, "load", return_value=lock),
                mock.patch.object(transport.subprocess, "run", side_effect=local_fetch),
                mock.patch.dict(
                    os.environ,
                    {
                        "GIT_CONFIG_COUNT": "1",
                        "GIT_CONFIG_KEY_0": "core.autocrlf",
                        "GIT_CONFIG_VALUE_0": "true",
                    },
                ),
            ):
                output = transport.source_archive(
                    directory, target, "fixture-key\r\n\r\n"
                )
            self.assertEqual(output.read_bytes(), expected.getvalue())
            self.assertEqual((target / "read-key").read_bytes(), b"fixture-key\n")


if __name__ == "__main__":
    unittest.main()
