"""Prove disposable SQL cleanup preserves foreign and pre-existing resources."""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

import qualify_research_sql_workflow as subject


class SqlWorkflowCleanupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.baseline = {
            "containers": set(),
            "volumes": {"retained"},
            "networks": {"bridge"},
        }
        self.current = {
            "containers": {"container"},
            "volumes": {"retained", "anonymous"},
            "networks": {"bridge"},
        }
        self.rows = {
            "container": {
                "Config": {"Labels": {"com.docker.compose.project": "qa-owner"}},
                "Mounts": [
                    {"Type": "volume", "Name": "anonymous"},
                    {"Type": "volume", "Name": "retained"},
                ],
            },
            "anonymous": {"Labels": None},
        }
        self.mutations: list[tuple[str, ...]] = []
        patcher = mock.patch.multiple(
            subject,
            BEFORE=self.baseline,
            ENGINE="fixture",
            SCOPE="qa-owner",
            create=True,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def docker(self, *args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "info":
            output = "fixture"
        elif "inspect" in args:
            output = json.dumps([self.rows[args[-1]]])
        else:
            self.mutations.append(args)
            output = ""
        return subprocess.CompletedProcess(args, 0, output, "")

    def cleanup(self) -> bool:
        with mock.patch.object(
            subject, "inventory", side_effect=[self.current, self.baseline]
        ), mock.patch.object(subject, "docker", side_effect=self.docker):
            return subject.cleanup()

    def test_new_anonymous_volume_requires_owned_container_provenance(self) -> None:
        self.assertTrue(self.cleanup())
        self.assertEqual(
            self.mutations,
            [("rm", "--force", "container"), ("volume", "rm", "anonymous")],
        )

    def test_unknown_volume_prevents_every_cleanup_effect(self) -> None:
        self.current["volumes"].add("unrelated")
        self.rows["unrelated"] = {"Labels": None}
        with self.assertRaisesRegex(AssertionError, "FOREIGN_RESOURCE_PRESERVED"):
            self.cleanup()
        self.assertEqual(self.mutations, [])

    def test_similar_project_prefix_does_not_authorize_removal(self) -> None:
        self.rows["container"]["Config"]["Labels"][
            "com.docker.compose.project"
        ] = "qa-ownerforeign"
        with self.assertRaisesRegex(AssertionError, "FOREIGN_RESOURCE_PRESERVED"):
            self.cleanup()
        self.assertEqual(self.mutations, [])


if __name__ == "__main__":
    unittest.main()
