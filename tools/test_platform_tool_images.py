"""Guard node-local operator builds and receipt-bound native image references."""

from __future__ import annotations

import copy
from dataclasses import replace
import unittest
from unittest import mock

import platform_build as subject
import platform_workflow as workflow
import test_platform_build as build_fixtures
import test_platform_native as native_fixtures


class ToolBuildTest(unittest.TestCase):
    def setUp(self):
        self.base = build_fixtures.PlatformBuildTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.root = self.base.root
        self.context = self.base.context
        self.value = self.base.value
        source = self.context.roots["infrastructure"]
        (source / "spire").mkdir()
        recipe = source / "spire/Dockerfile"
        recipe.write_text(
            "FROM scratch AS runtime\nFROM runtime AS operator-installer\n"
        )
        self.context.manifests["infrastructure"]["files"]["spire/Dockerfile"] = {
            "sha256": subject.preflight.sha(recipe)
        }
        self.context.catalogs["infrastructure"] = {
            "product": "platform-infrastructure",
            "roles": [
                {
                    "id": "spire-operator",
                    "owner": "spire",
                    "kind": "operation",
                    "opaque": False,
                }
            ],
        }
        self.tool = {
            "node": "node-a",
            "role": "platform-infrastructure/spire-operator",
            "context": "spire",
            "recipe": "spire/Dockerfile",
            "source_sha256": "sha256:" + subject.preflight.sha(recipe),
            "target": "operator-installer",
            "build_arguments": {},
        }
        self.value["tool_builds"] = {"installer-a": self.tool}

    def test_tools_reuse_builder_without_changing_runtime_inventory(self):
        original = copy.deepcopy(self.context.inventory)
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk) as sdk:
            result = subject.run_plan(plan, self.root / "state")
            sdk.reset_mock()
            bound = subject.bind_results(
                plan, self.base.write("result.json", result), self.root / "state"
            )
        self.assertEqual(original, self.context.inventory)
        self.assertEqual([r["instance"] for r in result["builds"]], ["worker-a"])
        self.assertEqual([r["tool"] for r in result["tool_builds"]], ["installer-a"])
        tool = bound.build_preparation["tool_images"]["installer-a"]
        self.assertEqual(tool["node"], "node-a")
        self.assertEqual(tool["target"], "operator-installer")
        self.assertEqual(
            tool["native_image_id"], self.base.projection["native_image_id"]
        )
        actions = [c.args[1]["action"] for c in sdk.call_args_list]
        self.assertEqual(actions, ["pack", "deliver", "status"] * 2)
        self.assertFalse(result["queue_resume_issued"])
        self.assertFalse(result["image_admission_verified"])

    def test_tools_only_plan_and_explicit_empty_extension(self):
        self.context.inventory["instances"][0].pop("build")
        self.context.inventory["instances"][0]["image"] = "sha256:" + "a" * 64
        self.value["builds"] = {}
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk):
            result = subject.run_plan(plan, self.root / "state")
        self.assertEqual(result["builds"], [])
        self.assertEqual(len(result["tool_builds"]), 1)
        self.value["tool_builds"] = {}
        with self.assertRaisesRegex(subject.BuildError, "TOOL_SCOPE_INVALID"):
            self.base.plan()

    def test_all_tool_bindings_are_validated_before_sdk(self):
        invalid = [
            {"node": "unknown"},
            {"role": "research/worker"},
            {"role": "research/provider"},
            {"context": "../spire"},
            {"source_sha256": "sha256:" + "f" * 64},
            {"build_arguments": {"API_KEY": "placeholder"}},
            {"target": "runtime;command"},
            {"unexpected": True},
        ]
        for patch in invalid:
            with self.subTest(patch=patch):
                self.value["tool_builds"]["installer-a"] = {**self.tool, **patch}
                with mock.patch.object(workflow, "sdk") as sdk:
                    with self.assertRaises(subject.BuildError):
                        self.base.plan()
                sdk.assert_not_called()

    def test_tool_id_collision_and_opaque_operation_are_refused(self):
        for name in ["worker-a", "external", "../tool", "a/b", ""]:
            with self.subTest(name=name):
                self.value["tool_builds"] = {name: self.tool}
                with self.assertRaisesRegex(subject.BuildError, "TOOL_ID_INVALID"):
                    self.base.plan()
        self.value["tool_builds"] = {"installer-a": self.tool}
        self.context.catalogs["infrastructure"]["roles"][0]["opaque"] = True
        with self.assertRaisesRegex(subject.BuildError, "OPAQUE_FORBIDDEN"):
            self.base.plan()

    def test_same_image_on_two_nodes_keeps_separate_target_operations(self):
        node = copy.deepcopy(self.context.inventory["nodes"][0])
        node.update(id="node-b", executor={"kind": "ssh", "reference": "operator:b"})
        self.context.inventory["nodes"].append(node)
        binding = self.base.write("binding-b.json", {"kind": "ssh"})
        self.value["bindings"]["operator:b"] = str(binding)
        self.value["nodes"]["node-b"] = copy.deepcopy(self.value["nodes"]["node-a"])
        self.value["nodes"]["node-b"]["journal_root"] = str(self.root / "journal-b")
        self.value["tool_builds"]["installer-b"] = {**self.tool, "node": "node-b"}
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk) as sdk:
            first = subject.run_plan(plan, self.root / "state")
            repeat = subject.run_plan(plan, self.root / "state")
        self.assertEqual(first, repeat)
        self.assertEqual(len({r["operation"] for r in first["tool_builds"]}), 2)
        requests = [
            c.args[1] for c in sdk.call_args_list if c.args[1]["action"] == "execute"
        ]
        self.assertEqual({r["binding"]["kind"] for r in requests}, {"local", "ssh"})
        self.assertTrue(
            all(r["request"]["procedure"] == "owner-build" for r in requests)
        )

    def test_tool_result_coverage_and_forged_image_are_refused(self):
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk):
            result = subject.run_plan(plan, self.root / "state")
            for mutation in [
                "missing",
                "duplicate",
                "wrong-label",
                "foreign-node",
                "image",
            ]:
                with self.subTest(mutation=mutation):
                    bad = copy.deepcopy(result)
                    row = bad["tool_builds"][0]
                    if mutation == "missing":
                        bad["tool_builds"] = []
                    elif mutation == "duplicate":
                        bad["tool_builds"].append(copy.deepcopy(row))
                    elif mutation == "wrong-label":
                        row["instance"] = row.pop("tool")
                    elif mutation == "foreign-node":
                        row["node"] = "node-b"
                    else:
                        row["owner_result"]["native_image_id"] = "sha256:" + "f" * 64
                    with self.assertRaises(subject.BuildError):
                        subject.bind_results(
                            plan, self.base.write("bad.json", bad), self.root / "state"
                        )

    def test_tool_status_cannot_build_and_unknown_result_blocks(self):
        self.context.inventory["instances"][0].pop("build")
        self.value["builds"] = {}
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk) as sdk:
            result = subject.run_plan(plan, self.root / "state", observe_only=True)
        self.assertEqual(
            [c.args[1]["action"] for c in sdk.call_args_list],
            ["pack", "deliver", "status"],
        )
        self.assertEqual(result["status"], "PLATFORM_OWNER_IMAGES_OBSERVED")

        def unknown(plan, value, evidence, **kwargs):
            return (
                {"status": "RESULT_UNKNOWN"}
                if value["action"] == "execute"
                else self.base.sdk(plan, value, evidence)
            )

        with mock.patch.object(workflow, "sdk", side_effect=unknown) as sdk:
            with self.assertRaisesRegex(subject.BuildError, "RECONCILIATION_REQUIRED"):
                subject.run_plan(plan, self.root / "other-state")
        self.assertEqual(len(sdk.call_args_list), 3)


class NativeToolReferenceTest(unittest.TestCase):
    def setUp(self):
        self.base = native_fixtures.NativeWorkflowTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.base.context.inventory["nodes"][0]["platform"] = "linux/arm64"
        preparation = {
            "bindings": workflow.node_bindings(self.base.context, self.base.workflow),
            "node_environments": {"node-a": {}},
            "tool_images": {},
        }
        for key, target, image in [
            ("runtime", "runtime", self.base.base.image),
            ("installer", "operator-installer", "sha256:" + "b" * 64),
        ]:
            preparation["tool_images"][key] = {
                "node": "node-a",
                "source": "infrastructure",
                "owner": "spire",
                "role": "platform-infrastructure/spire-operator",
                "target": target,
                "platform": "linux/arm64",
                "native_image_id": image,
            }
            self.base.template["native_lifecycle"][key + "_image"] = {"build_tool": key}
        self.base.context = replace(self.base.context, build_preparation=preparation)
        self.base.base.context = self.base.context

    def test_references_resolve_in_owner_definition_without_template_mutation(self):
        original = copy.deepcopy(self.base.template)
        plan = self.base.plan()
        with mock.patch.object(workflow, "sdk", side_effect=self.base.sdk):
            workflow.owner_call(plan, plan.steps[0], "start", "d" * 64, self.base.root)
        self.assertEqual(original, self.base.template)
        self.assertEqual(original, plan.templates["config:owner"])
        definition = next(iter(self.base.definitions.values()))
        self.assertEqual(
            definition["native_lifecycle"]["runtime_image"], self.base.base.image
        )
        self.assertEqual(
            definition["native_lifecycle"]["installer_image"], "sha256:" + "b" * 64
        )

    def test_wrong_node_source_role_stage_platform_and_mutable_image_fail_before_sdk(
        self,
    ):
        tools = self.base.context.build_preparation["tool_images"]
        original = copy.deepcopy(tools["installer"])
        for patch in [
            {"node": "node-b"},
            {"source": "research-platform"},
            {"owner": "other"},
            {"role": "platform-infrastructure/spire-server"},
            {"target": "runtime"},
            {"platform": "linux/amd64"},
            {"native_image_id": "mutable:latest"},
        ]:
            with self.subTest(patch=patch):
                tools["installer"] = {**original, **patch}
                with mock.patch.object(workflow, "sdk") as sdk:
                    with self.assertRaises(workflow.WorkflowError):
                        self.base.plan()
                sdk.assert_not_called()

    def test_missing_or_malformed_reference_cannot_use_other_daemon_cache(self):
        for reference in [
            {"build_tool": "missing"},
            {"build_tool": []},
            {"build_tool": "installer", "node": "node-b"},
        ]:
            with self.subTest(reference=reference):
                self.base.template["native_lifecycle"]["installer_image"] = reference
                with self.assertRaises(workflow.WorkflowError):
                    self.base.plan()

    def test_changed_tool_binding_after_compile_is_refused_before_effects(self):
        plan = self.base.plan()
        self.base.context.build_preparation["tool_images"]["installer"][
            "node"
        ] = "node-b"
        with mock.patch.object(workflow, "sdk") as sdk:
            with self.assertRaisesRegex(workflow.WorkflowError, "PLAN_INPUT_CHANGED"):
                workflow.run_plan(plan, self.base.root / "state")
        sdk.assert_not_called()
