"""Protect native dispatch, exact authoritative start lookup and old workflow compatibility."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import time
import unittest
from unittest import mock

import platform_workflow as subject
import test_platform_workflow as fixtures


class NativeWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.base = fixtures.PreparedWorkflowTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.root = self.base.root
        self.context = self.base.context
        self.template = self.base.template
        self.workflow = self.base.workflow
        self.workflow["steps"] = [self.workflow["steps"][0]]
        self.workflow["steps"][0]["needs"] = []
        self.context.catalogs["infrastructure"] = {
            "product": "platform-infrastructure",
            "roles": [
                {
                    "id": "spire-server",
                    "kind": "runtime",
                    "owner": "spire",
                    "recipes": ["spire/compose.yml"],
                }
            ],
        }
        self.context.manifests["infrastructure"]["files"].update(
            {
                "spire/compose.yml": {"sha256": "e" * 64},
                "tools/spire_runtime.py": {"sha256": "f" * 64},
            }
        )
        self.context.inventory["instances"][0][
            "role"
        ] = "platform-infrastructure/spire-server"
        self.template.update(
            recipes=["spire/compose.yml"],
            native_lifecycle={
                "kind": "spire",
                "runtime_image": self.base.image,
                "installer_image": "sha256:" + "b" * 64,
                "input_directory": str(
                    Path(self.template["project_directory"]) / "secrets/native"
                ),
                "server": {"bind_address": "172.16.0.1", "public_port": 28081},
            },
        )
        self.refresh()
        environment = mock.patch.dict(
            os.environ,
            {"DRP_SPIRE_DOCKER_SOCKET_APPROVAL": "operator-root-equivalent-v1"},
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.definitions = {}
        self.requests = []
        self.original = None
        self.lookup_status = "COMMAND_SUCCEEDED"
        self.projection = {
            "status": "OWNER_ROLE_RUNNING",
            "configuration_sha256": "d" * 64,
            "container_id": "c" * 64,
            "native_image_id": self.base.image,
            "incarnation_sha256": "e" * 64,
            "health": "healthy",
        }
        self.mutations = 0

    def refresh(self):
        self.base.write("template.json", self.template)
        self.context.inventory["instances"][0]["configuration_sha256"] = (
            "sha256:" + subject.preflight.sha(self.base.template_file)
        )

    def plan(self):
        self.refresh()
        return self.base.plan()

    def sdk(self, plan, value, evidence, **kwargs):
        if value["action"] == "pack":
            path = Path(value["root"]) / "definition.json"
            body = path.read_bytes()
            checksum = hashlib.sha256(body).hexdigest()
            self.definitions[checksum] = json.loads(body)
            return {"manifest": {"identity": checksum}}
        if value["action"] == "deliver":
            return {
                "status": "ARTIFACT_MATERIALIZED",
                "path": str(self.root / "delivered" / value["manifest"]["identity"]),
            }
        request = value["request"]
        self.requests.append(copy.deepcopy(value))
        self.assertEqual(request["procedure"], "spire-runtime")
        definition = self.definitions[request["arguments"][-1]]
        if value["action"] == "status":
            if self.original is None:
                return {"status": "NOT_OBSERVED"}
            self.assertEqual(
                request,
                self.original,
                "Current observation must reconstruct the exact original start request",
            )
            return {"status": self.lookup_status, "owner_result": self.projection}
        action = request["arguments"][0]
        if action == "plan":
            self.assertIsNone(definition["expected_runtime"])
            result = {
                "status": "OWNER_NATIVE_PLANNED",
                "configuration_sha256": "d" * 64,
            }
        elif action == "start":
            self.assertIsNone(definition["expected_runtime"])
            if self.original is None:
                self.original = copy.deepcopy(request)
                self.mutations += 1
            else:
                self.assertEqual(request, self.original)
            result = self.projection
        else:
            self.assertEqual(action, "status")
            expected = {
                key: self.projection[key]
                for key in [
                    "configuration_sha256",
                    "container_id",
                    "native_image_id",
                    "incarnation_sha256",
                ]
            }
            self.assertEqual(definition["expected_runtime"], expected)
            result = self.projection
        return {"status": "COMMAND_SUCCEEDED", "owner_result": result}

    def test_apply_replay_and_status_bind_the_existing_target_start_receipt(self):
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            first = subject.run_plan(plan, self.root / "controller")
            repeat = subject.run_plan(plan, self.root / "controller")
            observed = subject.run_plan(
                plan, self.root / "controller", observe_only=True
            )
        self.assertEqual(first["steps"], repeat["steps"])
        self.assertEqual(observed["steps"], first["steps"])
        self.assertEqual(self.mutations, 1)
        self.assertTrue(any(row["action"] == "status" for row in self.requests))
        self.assertFalse(first["queue_resume_issued"])
        self.assertFalse(first["owner_readiness_verified"])

    def test_missing_start_receipt_does_not_execute_native_status_or_start(self):
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            result = subject.owner_call(
                plan, plan.steps[0], "status", "d" * 64, self.root
            )
        self.assertEqual(result["status"], "OWNER_ROLE_ABSENT")
        self.assertEqual(self.mutations, 0)
        self.assertEqual([row["action"] for row in self.requests], ["status"])

    def test_unknown_start_receipt_requires_reconciliation_before_native_observation(
        self,
    ):
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            subject.owner_call(plan, plan.steps[0], "start", "d" * 64, self.root)
            self.lookup_status = "RESULT_UNKNOWN"
            with self.assertRaisesRegex(
                subject.WorkflowError, "NATIVE_START_RECONCILIATION"
            ):
                subject.owner_call(plan, plan.steps[0], "status", "d" * 64, self.root)
        self.assertEqual(self.mutations, 1)
        self.assertEqual(self.requests[-1]["action"], "status")

    def test_current_deadline_does_not_change_original_start_request_identity(self):
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            subject.owner_call(plan, plan.steps[0], "start", "d" * 64, self.root)
            subject.owner_call(
                plan,
                plan.steps[0],
                "status",
                "d" * 64,
                self.root,
                deadline=time.monotonic() + 30,
            )
        lookup = [row["request"] for row in self.requests if row["action"] == "status"][
            -1
        ]
        self.assertEqual(lookup["timeout_seconds"], 1800)
        self.assertLess(self.requests[-1]["request"]["timeout_seconds"], 31)
        self.assertEqual(self.mutations, 1)

    def test_malformed_start_projection_is_not_forwarded_to_owner(self):
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            subject.owner_call(plan, plan.steps[0], "start", "d" * 64, self.root)
            self.projection["incarnation_sha256"] = "invalid"
            with self.assertRaisesRegex(
                subject.WorkflowError, "NATIVE_START_RECEIPT_INVALID"
            ):
                subject.owner_call(plan, plan.steps[0], "status", "d" * 64, self.root)
        self.assertEqual(self.requests[-1]["action"], "status")

    def test_native_extension_cannot_select_other_owner_or_missing_executor(self):
        self.context.inventory["instances"][0]["role"] = "research/worker"
        self.template["recipes"] = ["compose.json"]
        with self.assertRaisesRegex(subject.WorkflowError, "NATIVE_ROLE_OR_EXECUTOR"):
            self.plan()
        self.context.inventory["instances"][0][
            "role"
        ] = "platform-infrastructure/spire-server"
        self.template["recipes"] = ["spire/compose.yml"]
        del self.context.manifests["infrastructure"]["files"]["tools/spire_runtime.py"]
        with self.assertRaisesRegex(subject.WorkflowError, "NATIVE_ROLE_OR_EXECUTOR"):
            self.plan()

    def test_native_configuration_is_validated_before_any_sdk_effect(self):
        original = copy.deepcopy(self.template["native_lifecycle"])
        for patch in [
            {"installer_image": "mutable:latest"},
            {"input_directory": "/other-owner/inputs"},
            {"server": {"bind_address": "127.0.0.1", "public_port": True}},
            {"kind": "arbitrary"},
        ]:
            with self.subTest(patch=patch):
                self.template["native_lifecycle"] = {**original, **patch}
                with mock.patch.object(subject, "sdk") as sdk:
                    with self.assertRaises(subject.WorkflowError):
                        self.plan()
                sdk.assert_not_called()

    def test_native_prepared_inputs_are_all_hash_bound_on_target(self):
        environment = self.root / "native.env"
        environment.write_text("PUBLIC_ENDPOINT=https://separate-node.example:28081\n")
        environment.chmod(0o600)
        initial = self.base.write("native-plan.json", {"owner": "infrastructure-spire"})
        workspace = self.root / "artifacts/native-workspace"
        self.template.update(
            project_directory=str(workspace),
            env_file=str(workspace / ".env"),
            inputs={str(workspace / ".env"): subject.preflight.sha(environment)},
        )
        self.template["native_lifecycle"]["input_directory"] = str(
            workspace / "secrets/native"
        )
        self.workflow["preparations"] = {
            "config:owner": {
                "node": "node-a",
                "role": "platform-infrastructure/spire-server",
                "environment_file": str(environment),
                "private_files": {
                    "secrets/native/plan.json": {
                        "source": str(initial),
                        "sha256": subject.preflight.sha(initial),
                        "mode": 0o600,
                    }
                },
            }
        }
        self.context.manifests["infrastructure"]["files"]["tools/owner_prepare.py"] = {
            "sha256": "f" * 64
        }
        plan = self.plan()
        with mock.patch.object(subject, "sdk", side_effect=self.sdk):
            subject.owner_call(plan, plan.steps[0], "start", "d" * 64, self.root)
        self.assertEqual(
            self.original["inputs"][str(workspace / "secrets/native/plan.json")],
            subject.preflight.sha(initial),
        )
