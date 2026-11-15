"""Compare real Compose models without daemon access or private configuration."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OWNERS = {
    "zone-ingestion": "AELEV_ZIS",
    "base-screening": "AELEV_BSS",
    "advance-screening": "AELEV_ASC",
}
VOLUME_OWNERS = {**OWNERS, "deep-screening": "AELEV_DSS"}


def clean_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
    }


def resolve(directory: Path, profiles: tuple[str, ...] = ()) -> dict[str, Any]:
    command = ["docker", "compose", "--env-file", str(directory / ".env")]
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
        raise AssertionError("PUBLIC_COMPOSE_FIXTURE_INVALID: " + result.stderr)
    return json.loads(result.stdout)


@unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI is required")
class CompositionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="aelev-discovery-config-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        shutil.copyfile(ROOT / "compose.yml", self.directory / "compose.yml")
        shutil.copyfile(ROOT / ".env.example", self.directory / ".env")
        for owner in OWNERS:
            target = self.directory / owner
            target.mkdir()
            shutil.copyfile(ROOT / owner / "compose.yml", target / "compose.yml")
            if owner == "advance-screening":
                shutil.copyfile(
                    ROOT / owner / "compose.source.yml", target / "compose.source.yml"
                )
            for parent in (ROOT / owner).glob("compose.compute-*.yml"):
                shutil.copyfile(parent, target / parent.name)
            shutil.copyfile(ROOT / owner / ".env.example", target / ".env")
        deep = self.directory / "deep-screening"
        deep.mkdir()
        shutil.copyfile(ROOT / "deep-screening/compose.yml", deep / "compose.yml")
        shutil.copyfile(ROOT / "deep-screening/.env.example", deep / ".env")

    def test_compute_client_profile_remains_owned_in_common_composition(self) -> None:
        owner = self.directory / "advance-screening"
        with (owner / ".env").open("a") as stream:
            stream.write("\nAELEV_ASC_COMPUTE_CONNECTION_PROFILE=remote\n")
        combined = resolve(self.directory, ("runtime",))
        standalone = resolve(owner, ("runtime",))
        for role in ("worker",):
            name = "advance-screening-" + role
            self.assertEqual(combined["services"][name], standalone["services"][name])
            self.assertIn(
                "advance-screening-compute-access",
                combined["services"][name]["networks"],
            )
        self.assertFalse(
            any(name.endswith("-connection") for name in combined["services"])
        )

    def test_root_owns_only_composition(self) -> None:
        self.assertTrue((ROOT / "deep-screening").is_dir())
        self.assertFalse((ROOT / "source-research").exists())
        keys = {
            line.split("=", 1)[0]
            for line in (ROOT / ".env.example").read_text().splitlines()
            if line and not line.startswith("#")
        }
        self.assertEqual(keys, {"AELEV_DISCOVERY_ENGINE_COMPOSE_PROJECT"})
        source = (ROOT / "compose.yml").read_text()
        for forbidden in ("services:", "networks:", "volumes:", "secrets:", "build:"):
            self.assertNotIn(forbidden, source)
        self.assertEqual(source.count("project_directory:"), 4)
        self.assertEqual(source.count("env_file:"), 3)
        self.assertNotIn("discovery-scope/compose.yml", source)
        self.assertIn("deep-screening/compose.yml", source)
        self.assertNotIn("../infrastructure", source)
        self.assertTrue((ROOT / "deep-screening/compose.yml").exists())

    def test_selected_owner_release_is_identical_in_both_entry_points(self) -> None:
        owner = self.directory / "advance-screening"
        selected = resolve(owner, ("*",))
        selected["services"]["advance-screening-worker"][
            "image"
        ] = "aelev/fixture:sealed-owner-release"
        (owner / "selected.compose.json").write_text(json.dumps(selected))
        with (owner / ".env").open("a") as stream:
            stream.write(
                "\nAELEV_ASC_DEPLOYMENT_COMPOSE_FILE=./selected.compose.json\n"
            )
        combined = resolve(self.directory, ("*",))
        standalone = resolve(owner, ("*",))
        for name, service in standalone["services"].items():
            self.assertEqual(combined["services"][name], service)
        self.assertEqual(
            standalone["services"]["advance-screening-worker"]["image"],
            "aelev/fixture:sealed-owner-release",
        )
        self.assertIn("deep-screening-api", combined["services"])
        self.assertIn("deep-screening-ui", combined["services"])

    def test_missing_selected_release_fails_instead_of_starting_old_source(
        self,
    ) -> None:
        owner = self.directory / "advance-screening"
        with (owner / ".env").open("a") as stream:
            stream.write("\nAELEV_ASC_DEPLOYMENT_COMPOSE_FILE=./missing.compose.json\n")
        for directory in (owner, self.directory):
            with self.assertRaisesRegex(
                AssertionError, "PUBLIC_COMPOSE_FIXTURE_INVALID"
            ):
                resolve(directory)

    def test_owner_role_images_can_preserve_existing_installation(self) -> None:
        roles = {
            "zone-ingestion": {"API": "api", "STATUS": "status-publisher"},
            "base-screening": {
                "STATUS": "status-publisher",
                "TOPIC_PROVISIONER": "topic-provisioner",
            },
            "advance-screening": {"STATUS": "status-publisher"},
        }
        for owner, overrides in roles.items():
            env = self.directory / owner / ".env"
            with env.open("a") as stream:
                for key in overrides:
                    stream.write(
                        f"\n{OWNERS[owner]}_{key}_IMAGE=aelev/fixture:{key.lower()}\n"
                    )
        model = resolve(self.directory, ("*",))
        for owner, overrides in roles.items():
            for key, role in overrides.items():
                self.assertEqual(
                    model["services"][owner + "-" + role]["image"],
                    "aelev/fixture:" + key.lower(),
                )

    def test_documented_profiles_exist_in_owner_model(self) -> None:
        for owner in (*OWNERS, "deep-screening"):
            model = resolve(self.directory / owner, ("*",))
            profiles = {
                profile
                for service in model["services"].values()
                for profile in service.get("profiles", [])
            }
            for relative in ("README.md", "USER_MANUAL.md", "deployment/runbook.md"):
                path = ROOT / owner / relative
                if path.is_file():
                    documented = set(
                        re.findall(r"--profile\s+([a-z][a-z0-9-]*)", path.read_text())
                    )
                    self.assertFalse(
                        documented - profiles, f"{path}: {documented - profiles}"
                    )

    def test_active_shell_and_ci_paths_use_current_owner_roots(self) -> None:
        repository = ROOT.parents[1]
        paths = list((repository / ".github/workflows").glob("*.yml"))
        for owner in (*OWNERS, "deep-screening"):
            for directory in ("host-runtime", "test", "tests", "deployment"):
                paths.extend((ROOT / owner / directory).rglob("*.sh"))
        for path in paths:
            source = path.read_text()
            for owner in (*OWNERS, "deep-screening"):
                self.assertNotIn("services/" + owner + "/", source, str(path))
        exercise = (ROOT / "zone-ingestion/test/run-kind-network-e2e.sh").read_text()
        self.assertIn('"$SERVICE_ROOT"', exercise)
        self.assertNotIn("REPOSITORY_ROOT", exercise)

    def test_full_runtime_definitions_equal_standalone_owners(self) -> None:
        combined = resolve(self.directory, ("*",))
        expected: dict[str, Any] = {}
        for owner in OWNERS:
            own = resolve(self.directory / owner, ("*",))
            self.assertFalse(set(expected) & set(own["services"]))
            self.assertTrue(all(n.startswith(owner + "-") for n in own["services"]))
            expected.update(own["services"])
            for section in ("volumes", "networks"):
                self.assertTrue(all(n.startswith(owner + "-") for n in own[section]))
            self.assertEqual(
                own["volumes"],
                {name: combined["volumes"][name] for name in own["volumes"]},
            )
        deep = resolve(self.directory / "deep-screening", ("*",))
        self.assertFalse(set(expected) & set(deep["services"]))
        expected.update(deep["services"])
        self.assertEqual(combined["services"], expected)

    def test_default_profiles_and_domain_pause_are_not_changed_by_root(self) -> None:
        combined = resolve(self.directory)
        expected = {
            name
            for owner in OWNERS
            for name in resolve(self.directory / owner)["services"]
        }
        self.assertEqual(set(combined["services"]), expected)
        self.assertNotIn("advance-screening-worker", expected)
        self.assertNotIn("advance-screening-consumer", expected)
        self.assertNotIn("base-screening-delta-consumer", expected)
        self.assertNotIn("zone-ingestion-worker", expected)
        self.assertIn("base-screening-triage-worker", expected)
        self.assertFalse(any("deep-screening" in name for name in expected))

    def test_physical_volume_names_do_not_depend_on_group_project(self) -> None:
        first = resolve(self.directory, ("*",))
        (self.directory / ".env").write_text(
            "AELEV_DISCOVERY_ENGINE_COMPOSE_PROJECT=aelev-other-config-test\n"
        )
        second = resolve(self.directory, ("*",))
        self.assertEqual(first["volumes"], second["volumes"])
        preserved_projects = {
            "zone-ingestion": "drp-zone-ingestion",
            "base-screening": "drp-base-screening",
            "advance-screening": "aelev-advance-screening",
        }
        for owner in OWNERS:
            for name, volume in first["volumes"].items():
                if name.startswith(owner + "-"):
                    logical = name.removeprefix(owner + "-")
                    self.assertEqual(
                        volume["name"], preserved_projects[owner] + "_" + logical
                    )

    def test_existing_volumes_are_external_without_configuration_replacement(
        self,
    ) -> None:
        fresh = resolve(self.directory, ("*",))
        for owner, prefix in VOLUME_OWNERS.items():
            with (self.directory / owner / ".env").open("a") as stream:
                stream.write("\n" + prefix + "_EXISTING_VOLUMES_EXTERNAL=true\n")
        existing = resolve(self.directory, ("*",))
        self.assertEqual(fresh["services"], existing["services"])
        for name, volume in existing["volumes"].items():
            self.assertTrue(volume["external"])
            self.assertEqual(volume["name"], fresh["volumes"][name]["name"])

    def test_private_networks_and_compatibility_aliases_are_owner_scoped(self) -> None:
        combined = resolve(self.directory, ("*",))
        for owner in OWNERS:
            telemetry = owner + "-telemetry"
            self.assertTrue(combined["networks"][telemetry]["internal"])
            api = combined["services"][owner + "-api"]
            self.assertIn("api", api["networks"][telemetry]["aliases"])
            for name, network in api["networks"].items():
                if combined["networks"][name].get("external"):
                    self.assertNotIn("api", network.get("aliases", []))
            for name, service in combined["services"].items():
                if name.startswith(owner + "-"):
                    self.assertTrue(
                        all(
                            network.startswith(owner + "-")
                            for network in service.get("networks", {})
                        )
                    )
                    self.assertNotIn("/var/run/docker.sock", json.dumps(service))

    def test_build_and_bind_paths_stay_inside_each_owner(self) -> None:
        combined = resolve(self.directory, ("*",))
        for owner in OWNERS:
            api = combined["services"][owner + "-api"]
            self.assertEqual(api["build"]["context"], str(self.directory / owner))
            ui = combined["services"][owner + "-ui"]
            self.assertEqual(ui["build"]["context"], str(self.directory / owner / "ui"))
            for name, service in combined["services"].items():
                if not name.startswith(owner + "-"):
                    continue
                for mount in service.get("volumes", []):
                    if mount["type"] == "bind":
                        self.assertTrue(
                            Path(mount["source"]).is_relative_to(
                                self.directory / owner
                            ),
                            (name, mount["source"]),
                        )

    def test_private_networks_are_not_merged_between_owners(self) -> None:
        combined = resolve(self.directory, ("*",))
        private = {
            name: copy.deepcopy(value)
            for name, value in combined["networks"].items()
            if not value.get("external")
        }
        self.assertEqual(len({v["name"] for v in private.values()}), len(private))
        for owner in OWNERS:
            self.assertIn(owner + "-telemetry", private)


if __name__ == "__main__":
    unittest.main()
