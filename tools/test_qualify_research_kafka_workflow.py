"""Disposable Kafka cleanup must establish ownership before any deletion."""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

import qualify_research_kafka_workflow as subject


class KafkaWorkflowCleanupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.before = {
            "containers": set(),
            "volumes": {"retained"},
            "networks": {"bridge"},
            "images": {"image"},
        }
        self.current = {
            **self.before,
            "containers": {"container"},
            "volumes": {"retained", "anonymous"},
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
        self.effects: list[tuple[str, ...]] = []
        patch = mock.patch.multiple(
            subject, BEFORE=self.before, ENGINE="fixture", SCOPE="qa-owner", create=True
        )
        patch.start()
        self.addCleanup(patch.stop)

    def docker(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        if arguments[0] == "info":
            output = "fixture"
        elif "inspect" in arguments:
            output = json.dumps([self.rows[arguments[-1]]])
        else:
            self.effects.append(arguments)
            output = ""
        return subprocess.CompletedProcess(arguments, 0, output, "")

    def cleanup(self) -> bool:
        with mock.patch.object(
            subject, "inventory", side_effect=[self.current, self.before]
        ), mock.patch.object(subject, "docker", side_effect=self.docker):
            return subject.cleanup()

    def test_owned_anonymous_volume_and_retained_volume_are_distinguished(self) -> None:
        self.assertTrue(self.cleanup())
        self.assertEqual(
            self.effects,
            [("rm", "--force", "container"), ("volume", "rm", "anonymous")],
        )

    def test_foreign_volume_stops_all_deletions(self) -> None:
        self.current["volumes"] = {*self.current["volumes"], "foreign"}
        self.rows["foreign"] = {"Labels": None}
        with self.assertRaisesRegex(AssertionError, "FOREIGN_RESOURCE_PRESERVED"):
            self.cleanup()
        self.assertEqual(self.effects, [])

    def test_similar_project_name_is_foreign(self) -> None:
        self.rows["container"]["Config"]["Labels"][
            "com.docker.compose.project"
        ] = "qa-ownerforeign"
        with self.assertRaisesRegex(AssertionError, "FOREIGN_RESOURCE_PRESERVED"):
            self.cleanup()
        self.assertEqual(self.effects, [])

    def test_changed_image_inventory_stops_all_deletions(self) -> None:
        self.current["images"] = {"image", "foreign-image"}
        with self.assertRaisesRegex(AssertionError, "IMAGE_BASELINE_CHANGED"):
            self.cleanup()
        self.assertEqual(self.effects, [])


if __name__ == "__main__":
    unittest.main()
