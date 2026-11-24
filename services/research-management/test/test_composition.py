"""Verify the Research Management Compose group without daemon mutations."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OWNERS = {
    "policy-management": {
        "volumes": "AELEV_PMS_EXISTING_VOLUMES_EXTERNAL",
        "networks": "AELEV_PMS_EXISTING_NETWORKS_EXTERNAL",
    },
    "discovery-scope": {
        "volumes": "AELEV_DSC_EXISTING_VOLUMES_EXTERNAL",
        "networks": "AELEV_DSC_EXISTING_NETWORKS_EXTERNAL",
    },
}


def clean_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
    }


def resolve(directory: Path, profiles: tuple[str, ...] = ("*",)) -> dict[str, Any]:
    command = ["docker", "compose", "--env-file", str(directory / ".env")]
    if (directory / "compose.selected.yml").is_file():
        command += ["--file", "compose.selected.yml"]
    for profile in profiles:
        command += ["--profile", profile]
    result = subprocess.run(
        command + ["config", "--no-env-resolution", "--format", "json"],
        cwd=directory,
        env=clean_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise AssertionError("RESEARCH_MANAGEMENT_COMPOSE_INVALID: " + result.stderr)
    return json.loads(result.stdout)


@unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI is required")
class CompositionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="aelev-research-management-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        shutil.copyfile(ROOT / "compose.yml", self.directory / "compose.yml")
        shutil.copyfile(ROOT / ".env.example", self.directory / ".env")
        for owner in OWNERS:
            target = self.directory / owner
            target.mkdir()
            shutil.copyfile(ROOT / owner / "compose.yml", target / "compose.yml")
            shutil.copyfile(ROOT / owner / ".env.example", target / ".env")
            for relative in (
                "compose.selected.yml",
                "deployment/compose.kafka-directory.yml",
                "deployment/compose.kafka-network.yml",
                "deployment/prepare_kafka_identity.py",
            ):
                source = ROOT / owner / relative
                if source.is_file():
                    destination = target / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)

    def test_root_owns_only_composition(self) -> None:
        source = (ROOT / "compose.yml").read_text()
        for forbidden in ("services:", "networks:", "volumes:", "secrets:", "build:"):
            self.assertNotIn(forbidden, source)
        self.assertEqual(source.count("project_directory:"), 2)
        self.assertEqual(source.count("env_file:"), 2)
        keys = {
            line.split("=", 1)[0]
            for line in (ROOT / ".env.example").read_text().splitlines()
            if line and not line.startswith("#")
        }
        self.assertEqual(keys, {"AELEV_RESEARCH_MANAGEMENT_COMPOSE_PROJECT"})

    def test_combined_services_equal_standalone_owners(self) -> None:
        combined = resolve(self.directory)
        expected: dict[str, Any] = {}
        for owner in OWNERS:
            standalone = resolve(self.directory / owner)
            self.assertFalse(set(expected) & set(standalone["services"]))
            self.assertTrue(
                all(name.startswith(owner + "-") for name in standalone["services"])
            )
            expected.update(standalone["services"])
        self.assertEqual(combined["services"], expected)

    def test_network_selector_keeps_the_complete_owner_model(self) -> None:
        with (self.directory / "policy-management/.env").open("a") as stream:
            stream.write(
                "\nAELEV_PMS_KAFKA_COMPOSE_FILE=./deployment/compose.kafka-network.yml\n"
                "AELEV_PMS_KAFKA_RUNTIME_IDENTITY_VOLUME=owner-runtime-identity\n"
                "AELEV_PMS_KAFKA_ADMIN_IDENTITY_VOLUME=owner-admin-identity\n"
            )
        combined = resolve(self.directory)
        expected: dict[str, Any] = {}
        for owner in OWNERS:
            expected.update(resolve(self.directory / owner)["services"])
        # This compares actual compiled images, builds, commands, environment,
        # mounts, resources and healthchecks, rather than mocked invocations.
        self.assertEqual(combined["services"], expected)
        self.assertIn("policy-management-kafka-admin-identity-preparer", expected)
        self.assertIn("policy-management-kafka-runtime-identity-preparer", expected)

    def test_compiled_python_commands_match_owner_package_interfaces(self) -> None:
        combined = resolve(self.directory)
        checked = 0
        for name, service in combined["services"].items():
            owner = next(owner for owner in OWNERS if name.startswith(owner + "-"))
            entrypoint = service.get("entrypoint")
            if not entrypoint and service.get("build"):
                build = service["build"]
                context = Path(build["context"])
                relative = context.relative_to(self.directory / owner)
                dockerfile = (
                    ROOT / owner / relative / build.get("dockerfile", "Dockerfile")
                )
                entries = [
                    json.loads(line.removeprefix("ENTRYPOINT "))
                    for line in dockerfile.read_text().splitlines()
                    if line.startswith("ENTRYPOINT [")
                ]
                entrypoint = entries[-1] if entries else None
            if not entrypoint or entrypoint[:2] != ["python", "-m"]:
                continue
            module = entrypoint[2]
            if not module.startswith(owner.replace("-", "_") + "."):
                continue
            source = ROOT / owner / "src" / (module.replace(".", "/") + ".py")
            self.assertTrue(source.is_file(), (name, module))
            checked += 1
            if not module.endswith(".runtime"):
                continue
            tree = ast.parse(source.read_text())
            roles: set[str] = set()
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_argument"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "role"
                ):
                    for keyword in node.keywords:
                        if keyword.arg == "choices":
                            roles.update(ast.literal_eval(keyword.value))
                if isinstance(node, ast.Compare):
                    for comparator in node.comparators:
                        if (
                            isinstance(comparator, ast.List)
                            and len(comparator.elts) == 1
                            and isinstance(comparator.elts[0], ast.Constant)
                            and isinstance(comparator.elts[0].value, str)
                        ):
                            roles.add(comparator.elts[0].value)
            command = service.get("command", ["api"])
            self.assertIn(command[0], roles, (name, module, command))
        self.assertGreaterEqual(checked, 10)

    def test_physical_volume_names_are_stable_and_reconnectable(self) -> None:
        fresh = resolve(self.directory)
        (self.directory / ".env").write_text(
            "AELEV_RESEARCH_MANAGEMENT_COMPOSE_PROJECT=aelev_other_group\n"
        )
        other_group = resolve(self.directory)
        self.assertEqual(fresh["volumes"], other_group["volumes"])
        for owner, flags in OWNERS.items():
            with (self.directory / owner / ".env").open("a") as stream:
                stream.write(f"\n{flags['volumes']}=true\n")
        existing = resolve(self.directory)
        self.assertEqual(fresh["services"], existing["services"])
        self.assertTrue(
            all(volume["external"] for volume in existing["volumes"].values())
        )
        self.assertEqual(
            {name: value["name"] for name, value in fresh["volumes"].items()},
            {name: value["name"] for name, value in existing["volumes"].items()},
        )

    def test_physical_network_names_are_stable_and_reconnectable(self) -> None:
        fresh = resolve(self.directory)
        (self.directory / ".env").write_text(
            "AELEV_RESEARCH_MANAGEMENT_COMPOSE_PROJECT=aelev_other_group\n"
        )
        other_group = resolve(self.directory)
        self.assertEqual(
            {name: value["name"] for name, value in fresh["networks"].items()},
            {name: value["name"] for name, value in other_group["networks"].items()},
        )
        for owner, flags in OWNERS.items():
            with (self.directory / owner / ".env").open("a") as stream:
                stream.write(f"\n{flags['networks']}=true\n")
        existing = resolve(self.directory)
        for name, value in fresh["networks"].items():
            if name.endswith(("-data", "-telemetry", "-operator", "-telemetry-uplink")):
                self.assertTrue(existing["networks"][name]["external"])
                self.assertEqual(value["name"], existing["networks"][name]["name"])

    def test_private_networks_remain_owner_scoped(self) -> None:
        combined = resolve(self.directory)
        private_names = {
            value["name"]
            for value in combined["networks"].values()
            if not value.get("external")
        }
        self.assertEqual(len(private_names), len(set(private_names)))
        for name, service in combined["services"].items():
            owner = next(owner for owner in OWNERS if name.startswith(owner + "-"))
            for network in service.get("networks", {}):
                if not combined["networks"][network].get("external"):
                    self.assertTrue(network.startswith(owner + "-"), (name, network))


if __name__ == "__main__":
    unittest.main()
