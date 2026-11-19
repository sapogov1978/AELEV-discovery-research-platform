"""Exercise real Compose merging without starting containers or reading secrets."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class OperatorComposeGroupsTest(unittest.TestCase):
    def test_pms_full_instances_own_disjoint_networks_and_technical_journals(
        self,
    ) -> None:
        docker = shutil.which("docker")
        if docker is None:
            self.skipTest("Docker Compose CLI is required")
        root = Path(__file__).resolve().parents[1]
        directory = root / "services/research-management/policy-management"
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("AELEV_")
        }
        with tempfile.TemporaryDirectory() as tmp:
            models = []
            for index in (1, 2):
                project = f"pms-instance-{index}"
                values = dict(
                    line.split("=", 1)
                    for line in (directory / ".env.example").read_text().splitlines()
                    if line and not line.startswith("#")
                )
                for key, value in values.items():
                    if value:
                        continue
                    if key.endswith("SUBNET"):
                        values[key] = f"10.239.{index + 20}.0/24"
                    elif key.endswith("BIND_ADDRESS"):
                        values[key] = "127.0.0.1"
                    elif key.endswith("PORT"):
                        values[key] = "19001"
                    elif key.endswith("IMAGE"):
                        values[key] = "aelev/compose-qualification:local"
                    else:
                        values[key] = tmp
                values["AELEV_PMS_COMPOSE_PROJECT"] = project
                values["AELEV_PMS_DATA_SUBNET"] = f"10.239.{index}.0/24"
                envfile = Path(tmp) / f"instance-{index}.env"
                envfile.write_text(
                    "".join(k + "=" + v + "\n" for k, v in values.items())
                )
                command = [
                    docker,
                    "compose",
                    "--project-directory",
                    str(directory),
                    "--env-file",
                    str(envfile),
                    "--profile",
                    "*",
                    "--file",
                    str(directory / "compose.yml"),
                    "--file",
                    str(directory / "deployment/compose.database-network.yml"),
                    "--file",
                    str(directory / "deployment/compose.kafka-network.yml"),
                ]
                before = subprocess.run(
                    command + ["config", "--format", "json"],
                    capture_output=True,
                    text=True,
                    env=environment,
                    timeout=30,
                )
                self.assertEqual(before.returncode, 0, before.stderr)
                after = subprocess.run(
                    command
                    + [
                        "--file",
                        str(directory / "deployment/compose.instance-resources.yml"),
                        "config",
                        "--format",
                        "json",
                    ],
                    capture_output=True,
                    text=True,
                    env=environment,
                    timeout=30,
                )
                self.assertEqual(after.returncode, 0, after.stderr)
                old, new = json.loads(before.stdout), json.loads(after.stdout)
                self.assertEqual(old["services"], new["services"])
                for name, previous in old["networks"].items():
                    current = dict(new["networks"][name])
                    previous = dict(previous)
                    if name in {
                        "policy-management-" + part
                        for part in (
                            "data",
                            "events",
                            "identity",
                            "operator",
                            "telemetry",
                        )
                    }:
                        self.assertEqual(current.pop("name"), project + "_" + name)
                        self.assertFalse(current.pop("external", False))
                        previous.pop("name", None)
                        previous.pop("external", None)
                    self.assertEqual(previous, current)
                for name, previous in old["volumes"].items():
                    current = dict(new["volumes"][name])
                    previous = dict(previous)
                    if name in {
                        "policy-management-status-data",
                        "policy-management-telemetry-data",
                    }:
                        self.assertEqual(current.pop("name"), project + "_" + name)
                        self.assertFalse(current.pop("external", False))
                        previous.pop("name", None)
                        previous.pop("external", None)
                    self.assertEqual(previous, current)
                models.append(new)
            for key, names in [
                (
                    "networks",
                    [
                        "policy-management-" + n
                        for n in ("data", "events", "identity", "operator", "telemetry")
                    ],
                ),
                (
                    "volumes",
                    [
                        "policy-management-status-data",
                        "policy-management-telemetry-data",
                    ],
                ),
            ]:
                left, right = ({m[key][n]["name"] for n in names} for m in models)
                self.assertTrue(left.isdisjoint(right))

    def test_api_preserves_existing_secret_group_without_duplicates(self) -> None:
        docker = shutil.which("docker")
        if docker is None:
            self.skipTest("Docker Compose CLI is required")
        version = subprocess.run(
            [docker, "compose", "version"], capture_output=True, timeout=15
        )
        if version.returncode:
            self.skipTest("Docker Compose CLI is required")
        root = Path(__file__).resolve().parents[1]
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("AELEV_")
        }
        for owner, group, prefix, setting in (
            ("policy-management", "research-management", "PMS", "TELEMETRY_SECRET_GID"),
            ("zone-ingestion", "discovery-engine", "ZIS", "SECRET_GID"),
            ("base-screening", "discovery-engine", "BSS", "SECRET_GID"),
            ("advance-screening", "discovery-engine", "ASC", "SECRET_GID"),
        ):
            directory = root / "services" / group / owner
            for gid in ("0", "20"):
                with (
                    self.subTest(owner=owner, gid=gid),
                    tempfile.TemporaryDirectory() as tmp,
                ):
                    values = dict(
                        line.split("=", 1)
                        for line in (directory / ".env.example")
                        .read_text()
                        .splitlines()
                        if line and not line.startswith("#")
                    )
                    for key, value in values.items():
                        if value:
                            continue
                        if key.endswith("BIND_ADDRESS"):
                            values[key] = "127.0.0.1"
                        elif key.endswith("SECRET_GID"):
                            values[key] = gid
                        elif key.endswith("PORT"):
                            values[key] = "19001"
                        elif key.endswith("IMAGE"):
                            values[key] = "aelev/compose-qualification:local"
                        elif key.endswith("DESCRIPTION_REVISION"):
                            values[key] = "12"
                        else:
                            values[key] = tmp
                    values[f"AELEV_{prefix}_{setting}"] = gid
                    envfile = Path(tmp) / "model.env"
                    envfile.write_text(
                        "".join(k + "=" + v + "\n" for k, v in values.items())
                    )
                    command = [
                        docker,
                        "compose",
                        "--project-directory",
                        str(directory),
                        "--env-file",
                        str(envfile),
                        "--profile",
                        "*",
                        "--file",
                        str(
                            directory
                            / (
                                "compose.source.yml"
                                if prefix == "ASC"
                                else "compose.yml"
                            )
                        ),
                    ]
                    models = []
                    for overlay in (False, True):
                        selected = list(command)
                        if overlay:
                            selected += [
                                "--file",
                                str(
                                    directory
                                    / "deployment/compose.operator-network.yml"
                                ),
                            ]
                        result = subprocess.run(
                            selected + ["config", "--format", "json"],
                            capture_output=True,
                            text=True,
                            env=environment,
                            timeout=30,
                        )
                        self.assertEqual(result.returncode, 0, result.stderr)
                        models.append(json.loads(result.stdout))
                    before, after = (
                        model["services"][owner + "-api"]["group_add"]
                        for model in models
                    )
                    self.assertEqual(before, [gid])
                    self.assertEqual(after, before)
                    self.assertEqual(len(after), len(set(after)))


if __name__ == "__main__":
    unittest.main()
