"""Protect source boundaries, native receipts and non-repeating build effects."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import uuid

import platform_build as subject


class PlatformBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        executor, owner = self.root / "executor", self.root / "owner"
        (executor / "tools").mkdir(parents=True)
        (executor / "tools/owner_build.py").write_text("# immutable executor\n")
        (owner / "service").mkdir(parents=True)
        (owner / "service/Dockerfile").write_text(
            "FROM scratch AS runtime\nARG PUBLIC_ORIGIN\nARG API_KEY\n"
        )
        checksum = subject.preflight.sha(owner / "service/Dockerfile")
        self.binding = self.write("binding.json", {"kind": "local"})
        self.context = subject.workflow.Context(
            lock={
                "sources": [{"admission_status": "SOURCE_RELEASE_CANDIDATE"}],
                "images": [],
            },
            inventory={
                "nodes": [
                    {
                        "id": "node-a",
                        "platform": "linux/arm64",
                        "executor": {"kind": "local", "reference": "operator:a"},
                    }
                ],
                "instances": [
                    {
                        "id": "worker-a",
                        "node": "node-a",
                        "role": "research/worker",
                        "build": {
                            "recipe": "service/Dockerfile",
                            "target": "runtime",
                            "source_sha256": "sha256:" + checksum,
                        },
                    },
                    {
                        "id": "external",
                        "node": "node-a",
                        "role": "research/provider",
                        "image": "example/provider@sha256:" + "a" * 64,
                    },
                ],
            },
            roots={"infrastructure": executor, "research-platform": owner},
            manifests={
                "infrastructure": {
                    "files": {
                        "tools/owner_build.py": {
                            "sha256": subject.preflight.sha(
                                executor / "tools/owner_build.py"
                            )
                        }
                    }
                },
                "research-platform": {
                    "files": {"service/Dockerfile": {"sha256": checksum}}
                },
            },
            catalogs={
                "infrastructure": {"product": "infrastructure", "roles": []},
                "research-platform": {
                    "product": "research",
                    "roles": [
                        {
                            "id": "worker",
                            "owner": "service",
                            "kind": "runtime",
                            "opaque": False,
                        },
                        {
                            "id": "provider",
                            "owner": "service",
                            "kind": "runtime",
                            "opaque": True,
                        },
                    ],
                },
            },
        )
        self.value = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:a": str(self.binding)},
            "nodes": {
                "node-a": {
                    "source_roots": {
                        name: str(root) for name, root in self.context.roots.items()
                    },
                    "artifact_root": str(self.root / "artifacts"),
                    "journal_root": str(self.root / "journal"),
                    "environment": {},
                }
            },
            "builds": {
                "worker-a": {
                    "context": "service",
                    "build_arguments": {"PUBLIC_ORIGIN": "https://ui.example"},
                }
            },
        }
        self.projection = {
            "status": "OWNER_IMAGE_BUILT",
            "platform": "linux/arm64",
            "native_image_id": "sha256:" + "c" * 64,
        }

    def write(self, name: str, value: dict) -> Path:
        path = self.root / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    def plan(self) -> subject.workflow.Plan:
        return subject.compile_plan(
            self.context, self.write("build-plan.json", self.value)
        )

    def sdk(self, plan, value, evidence, **kwargs):
        if value["action"] == "pack":
            return {"manifest": {"scope": "qualification"}}
        if value["action"] == "deliver":
            return {
                "status": "ARTIFACT_MATERIALIZED",
                "path": str(self.root / "delivered"),
            }
        return {"status": "COMMAND_SUCCEEDED", "owner_result": self.projection}

    def test_exact_build_coverage_leaves_opaque_image_untouched(self) -> None:
        plan = self.plan()
        self.assertEqual([row["id"] for row in plan.steps], ["worker-a"])
        self.assertEqual(plan.steps[0]["platform"], "linux/arm64")
        self.value["builds"]["external"] = copy.deepcopy(
            self.value["builds"]["worker-a"]
        )
        with self.assertRaisesRegex(subject.BuildError, "COVERAGE_INCOMPLETE"):
            self.plan()

    def test_missing_build_is_refused_before_any_sdk_call(self) -> None:
        self.value["builds"].clear()
        with mock.patch.object(subject.workflow, "sdk") as sdk:
            with self.assertRaisesRegex(subject.BuildError, "COVERAGE_INCOMPLETE"):
                self.plan()
        sdk.assert_not_called()

    def test_source_candidate_cannot_claim_deployment_admission(self) -> None:
        self.value["mode"] = "deployment"
        with self.assertRaisesRegex(subject.BuildError, "SOURCE_ADMISSION_REQUIRED"):
            self.plan()

    def test_builder_release_and_native_source_binding_are_required(self) -> None:
        files = self.context.manifests["infrastructure"]["files"]
        entry = files.pop("tools/owner_build.py")
        with self.assertRaisesRegex(subject.BuildError, "EXECUTOR_RELEASE_REQUIRED"):
            self.plan()
        files["tools/owner_build.py"] = entry
        (self.context.roots["research-platform"] / "service/Dockerfile").write_text(
            "FROM changed\n"
        )
        with self.assertRaisesRegex(subject.BuildError, "SOURCE_BINDING_INVALID"):
            self.plan()

    def test_path_escape_and_other_owner_context_are_refused(self) -> None:
        for context in (
            "../service",
            "/service",
            ".",
            "different",
            "service/../different",
        ):
            with self.subTest(context=context):
                self.value["builds"]["worker-a"]["context"] = context
                with self.assertRaises(subject.BuildError):
                    self.plan()

    def test_opaque_source_build_is_refused(self) -> None:
        self.context.inventory["instances"][0]["role"] = "research/provider"
        with self.assertRaisesRegex(subject.BuildError, "OPAQUE_FORBIDDEN"):
            self.plan()

    def test_secret_unknown_multiline_and_url_credentials_are_refused(self) -> None:
        for arguments in (
            {"API_KEY": "placeholder"},
            {"UNDECLARED": "x"},
            {"PUBLIC_ORIGIN": "https://user:pass@example"},
            {"PUBLIC_ORIGIN": "first\nsecond"},
        ):
            with self.subTest(arguments=arguments):
                self.value["builds"]["worker-a"]["build_arguments"] = arguments
                with self.assertRaisesRegex(subject.BuildError, "ARGUMENTS_INVALID"):
                    self.plan()

    def test_complete_scope_is_checked_before_effects(self) -> None:
        second = copy.deepcopy(self.context.inventory["instances"][0])
        second["id"] = "worker-b"
        second["build"]["source_sha256"] = "sha256:" + "f" * 64
        self.context.inventory["instances"].append(second)
        self.value["builds"]["worker-b"] = copy.deepcopy(
            self.value["builds"]["worker-a"]
        )
        with mock.patch.object(subject.workflow, "sdk") as sdk:
            with self.assertRaisesRegex(subject.BuildError, "SOURCE_BINDING_INVALID"):
                self.plan()
        sdk.assert_not_called()

    def test_build_uses_pinned_api_stable_operation_and_long_timeout(self) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk) as sdk:
            first = subject.run_plan(plan, self.root / "state")
            second = subject.run_plan(plan, self.root / "state")
        calls = [
            call for call in sdk.call_args_list if call.args[1]["action"] == "execute"
        ]
        self.assertEqual(len(calls), 2)
        requests = [call.args[1]["request"] for call in calls]
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(requests[0]["procedure"], "owner-build")
        self.assertEqual(requests[0]["timeout_seconds"], 7000)
        self.assertEqual(calls[0].kwargs["timeout_seconds"], 7120)
        self.assertEqual(first["builds"], second["builds"])
        self.assertFalse(first["ready_to_start"])
        self.assertFalse(first["image_admission_verified"])
        self.assertFalse(first["queue_resume_issued"])

    def test_unknown_result_stops_scope_without_automatic_retry(self) -> None:
        plan = self.plan()

        def unknown(plan, value, evidence, **kwargs):
            return (
                {"status": "RESULT_UNKNOWN"}
                if value["action"] == "execute"
                else self.sdk(plan, value, evidence)
            )

        with mock.patch.object(subject.workflow, "sdk", side_effect=unknown) as sdk:
            with self.assertRaisesRegex(subject.BuildError, "RECONCILIATION_REQUIRED"):
                subject.run_plan(plan, self.root / "state")
        self.assertEqual(len(sdk.call_args_list), 3)

    def test_changed_plan_and_source_state_directory_are_refused(self) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk):
            subject.run_plan(plan, self.root / "state")
        self.value["builds"]["worker-a"]["build_arguments"] = {}
        changed = self.plan()
        with mock.patch.object(subject.workflow, "sdk") as sdk:
            with self.assertRaisesRegex(
                subject.BuildError, "PLAN_CHANGED_NEW_SCOPE_REQUIRED"
            ):
                subject.run_plan(changed, self.root / "state")
            with self.assertRaisesRegex(
                subject.BuildError, "STATE_OUTSIDE_SOURCES_REQUIRED"
            ):
                subject.run_plan(
                    plan, self.context.roots["research-platform"] / "state"
                )
        sdk.assert_not_called()

    def test_mismatched_native_receipt_is_refused(self) -> None:
        plan = self.plan()
        self.projection["platform"] = "linux/amd64"
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk):
            with self.assertRaisesRegex(subject.BuildError, "RECEIPT_INVALID"):
                subject.run_plan(plan, self.root / "state")

    def test_changed_executor_is_refused_before_pack(self) -> None:
        plan = self.plan()
        (self.context.roots["infrastructure"] / "tools/owner_build.py").write_text(
            "changed\n"
        )
        with mock.patch.object(subject.workflow, "sdk") as sdk:
            with self.assertRaisesRegex(subject.BuildError, "EXECUTOR_CHANGED"):
                subject.run_plan(plan, self.root / "state")
        sdk.assert_not_called()

    def test_observation_cannot_execute_a_new_build(self) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk) as sdk:
            result = subject.run_plan(plan, self.root / "state", observe_only=True)
        actions = [call.args[1]["action"] for call in sdk.call_args_list]
        self.assertEqual(actions, ["pack", "deliver", "status"])
        self.assertEqual(result["status"], "PLATFORM_OWNER_IMAGES_OBSERVED")

    def test_changed_inventory_after_plan_is_refused_before_sdk(self) -> None:
        plan = self.plan()
        self.context.inventory["instances"][0]["node"] = "changed"
        with mock.patch.object(subject.workflow, "sdk") as sdk:
            with self.assertRaisesRegex(subject.BuildError, "PLAN_INPUT_CHANGED"):
                subject.run_plan(plan, self.root / "state")
        sdk.assert_not_called()

    def test_binding_uses_target_receipt_preserves_original_and_opaque_image(
        self,
    ) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk) as sdk:
            result = subject.run_plan(plan, self.root / "state")
            sdk.reset_mock()
            context = subject.bind_results(
                plan, self.write("result.json", result), self.root / "state"
            )
        self.assertEqual(
            [c.args[1]["action"] for c in sdk.call_args_list],
            ["pack", "deliver", "status"],
        )
        self.assertIn("build", self.context.inventory["instances"][0])
        self.assertNotIn("build", context.inventory["instances"][0])
        self.assertEqual(
            context.inventory["instances"][0]["image"],
            self.projection["native_image_id"],
        )
        self.assertEqual(
            context.inventory["instances"][1], self.context.inventory["instances"][1]
        )
        self.assertFalse(context.build_preparation["image_admission_verified"])

    def test_forged_result_cannot_replace_authoritative_native_image(self) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk):
            result = subject.run_plan(plan, self.root / "state")
            result = copy.deepcopy(result)
            result["builds"][0]["owner_result"]["native_image_id"] = (
                "sha256:" + "f" * 64
            )
            with self.assertRaisesRegex(
                subject.BuildError, "DIFFERS_FROM_TARGET_JOURNAL"
            ):
                subject.bind_results(
                    plan, self.write("forged.json", result), self.root / "state"
                )

    def test_mismatched_result_plan_scope_or_node_blocks_before_sdk(self) -> None:
        plan = self.plan()
        with mock.patch.object(subject.workflow, "sdk", side_effect=self.sdk):
            result = subject.run_plan(plan, self.root / "state")
        for field, value, code in [
            ("plan_sha256", "f" * 64, "RESULT_INVALID"),
            ("builds", [], "RESULT_COVERAGE_INVALID"),
            (
                "builds",
                [{**result["builds"][0], "node": "another-node"}],
                "RESULT_BINDING_INVALID",
            ),
        ]:
            with self.subTest(field=field), mock.patch.object(
                subject.workflow, "sdk"
            ) as sdk:
                changed = {**result, field: value}
                with self.assertRaisesRegex(subject.BuildError, code):
                    subject.bind_results(
                        plan,
                        self.write("changed-result.json", changed),
                        self.root / "state",
                    )
                sdk.assert_not_called()

    def test_absent_target_journal_never_triggers_a_build_during_observation(
        self,
    ) -> None:
        plan = self.plan()

        def absent(plan, value, evidence, **kwargs):
            return (
                {"status": "NOT_FOUND"}
                if value["action"] == "status"
                else self.sdk(plan, value, evidence)
            )

        with mock.patch.object(subject.workflow, "sdk", side_effect=absent) as sdk:
            with self.assertRaisesRegex(subject.BuildError, "OWNER_FAILED"):
                subject.run_plan(plan, self.root / "state", observe_only=True)
        self.assertNotIn("execute", [c.args[1]["action"] for c in sdk.call_args_list])

    def test_public_cli_never_bypasses_preflight(self) -> None:
        args = [
            "platform_build",
            "build",
            "--sources",
            "sources",
            "--inventory",
            "inventory",
            "--cosign",
            "cosign",
            "--build-plan",
            "plan",
            "--state",
            "state",
        ]
        with mock.patch.object(subject.sys, "argv", args), mock.patch.object(
            subject.workflow,
            "load_context",
            side_effect=subject.BuildError("PLATFORM_PREFLIGHT_REQUIRED"),
        ) as preflight_check, mock.patch.object(subject.workflow, "sdk") as sdk:
            self.assertEqual(subject.main(), 2)
        preflight_check.assert_called_once()
        sdk.assert_not_called()


if __name__ == "__main__":
    unittest.main()
