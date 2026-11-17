"""Protect prepared workflow admission, replay and fail-closed dependencies."""

from __future__ import annotations

import copy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import uuid

import platform_workflow as subject


class PreparedWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        self.image = "sha256:" + "a" * 64
        self.template = {
            "recipes": ["compose.json"],
            "project_directory": str(self.root / "workspace"),
            "project": "qualification",
            "env_file": str(self.root / "workspace" / "owner.env"),
            "inputs": {str(self.root / "workspace" / "owner.env"): "b" * 64},
            "configuration_sha256": None,
        }
        self.template_file = self.write("template.json", self.template)
        self.binding_file = self.write("binding.json", {"kind": "local"})
        self.configuration_hash = "sha256:" + subject.preflight.sha(self.template_file)

        def role(name: str, kind: str) -> dict:
            return {
                "id": name,
                "kind": kind,
                "owner": "qualification-owner",
                "recipes": ["compose.json"],
            }

        roots = {
            "infrastructure": self.root / "executor-source",
            "research-platform": self.root / "owner-source",
        }
        self.context = subject.Context(
            lock={"sources": [{"admission_status": "SOURCE_RELEASE_CANDIDATE"}]},
            inventory={
                "nodes": [
                    {
                        "id": "node-a",
                        "executor": {"kind": "local", "reference": "operator:local"},
                    }
                ],
                "instances": [
                    {
                        "id": "worker-a",
                        "node": "node-a",
                        "role": "research/worker",
                        "image": self.image,
                        "configuration_ref": "config:owner",
                        "configuration_sha256": self.configuration_hash,
                    }
                ],
            },
            roots=roots,
            manifests={
                name: {"files": {"compose.json": {"sha256": "c" * 64}}}
                for name in roots
            },
            catalogs={
                "infrastructure": {"product": "infrastructure", "roles": []},
                "research-platform": {
                    "product": "research",
                    "roles": [role("worker", "runtime"), role("migrate", "operation")],
                },
            },
        )
        self.workflow = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:local": str(self.binding_file)},
            "nodes": {
                "node-a": {
                    "source_roots": {name: str(root) for name, root in roots.items()},
                    "artifact_root": str(self.root / "artifacts"),
                    "journal_root": str(self.root / "journals"),
                    "environment": {},
                }
            },
            "configurations": {"config:owner": str(self.template_file)},
            "steps": [
                {
                    "id": "worker",
                    "action": "start",
                    "instance": "worker-a",
                    "needs": ["migration"],
                },
                {
                    "id": "migration",
                    "action": "task",
                    "node": "node-a",
                    "role": "research/migrate",
                    "image": self.image,
                    "configuration_ref": "config:owner",
                    "configuration_sha256": self.configuration_hash,
                    "needs": [],
                },
            ],
        }

    def write(self, name: str, value: dict) -> Path:
        path = self.root / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    def plan(self, value: dict | None = None) -> subject.Plan:
        return subject.compile_plan(
            self.context, self.write("workflow.json", value or self.workflow)
        )

    def assert_blocked(self, code: str, value: dict | None = None) -> None:
        with self.assertRaisesRegex(subject.WorkflowError, code):
            self.plan(value)

    def test_dependencies_order_task_before_runtime(self) -> None:
        plan = self.plan()
        self.assertEqual([row["id"] for row in plan.steps], ["migration", "worker"])
        self.assertEqual(plan.steps[-1]["image"], self.image)
        self.assertEqual(plan.steps[-1]["source"], "research-platform")

    def test_cycles_and_unknown_dependencies_are_refused(self) -> None:
        for needs, code in [
            (["worker"], "DEPENDENCY_CYCLE"),
            (["missing"], "DEPENDENCY_MISSING"),
        ]:
            value = copy.deepcopy(self.workflow)
            value["steps"][1]["needs"] = needs
            self.assert_blocked(code, value)

    def test_runtime_coverage_and_duplicate_instance_are_refused(self) -> None:
        value = copy.deepcopy(self.workflow)
        value["steps"].pop(0)
        self.assert_blocked("RUNTIME_COVERAGE_INCOMPLETE", value)
        value = copy.deepcopy(self.workflow)
        value["steps"].append({**value["steps"][0], "id": "second-start"})
        self.assert_blocked("INSTANCE_DUPLICATE", value)

    def test_mutable_image_is_refused(self) -> None:
        self.context.inventory["instances"][0]["image"] = "example/worker:latest"
        self.assert_blocked("IMMUTABLE_IMAGE_REQUIRED")

    def test_changed_shared_inventory_is_refused_before_owner_effects(self) -> None:
        plan = self.plan()
        self.context.inventory["instances"][0]["node"] = "changed"
        with mock.patch.object(subject, "owner_call") as owner_call:
            with self.assertRaisesRegex(subject.WorkflowError, "PLAN_INPUT_CHANGED"):
                subject.run_plan(plan, self.root / "state")
        owner_call.assert_not_called()

    def test_build_preparation_is_bound_to_startup_executor_and_plan_hash(self) -> None:
        original = self.plan()
        prepared = {
            "bindings": {"operator:local": {"kind": "local"}},
            "node_environments": {"node-a": {}},
            "result_sha256": "a" * 64,
            "image_admission_verified": False,
        }
        self.context = replace(self.context, build_preparation=prepared)
        bound = self.plan()
        self.assertNotEqual(bound.sha256, original.sha256)
        self.write("binding.json", {"kind": "local", "different_target": True})
        self.assert_blocked("BUILD_EXECUTOR_CHANGED")

    def test_local_build_receipt_does_not_grant_deployment_image_admission(
        self,
    ) -> None:
        prepared = {
            "bindings": {"operator:local": {"kind": "local"}},
            "node_environments": {"node-a": {}},
            "image_admission_verified": False,
        }
        self.context = replace(self.context, build_preparation=prepared)
        self.context.lock["sources"][0]["admission_status"] = "RELEASE_ADMITTED"
        value = copy.deepcopy(self.workflow)
        value["mode"] = "deployment"
        self.assert_blocked("BUILD_IMAGE_ADMISSION_REQUIRED", value)

    def test_two_replicas_cannot_claim_the_same_compose_service_slot(self) -> None:
        instance = {**self.context.inventory["instances"][0], "id": "worker-b"}
        self.context.inventory["instances"].append(instance)
        value = copy.deepcopy(self.workflow)
        value["steps"].append(
            {
                "id": "worker-replica",
                "action": "start",
                "instance": "worker-b",
                "needs": ["migration"],
            }
        )
        self.assert_blocked("REPLICA_SLOT_CONFLICT", value)

    def test_unbuilt_runtime_is_not_silently_skipped(self) -> None:
        del self.context.inventory["instances"][0]["image"]
        self.context.inventory["instances"][0]["build"] = {"recipe": "Dockerfile"}
        self.assert_blocked("BUILD_RECEIPT_REQUIRED")

    def test_task_cannot_execute_runtime_or_arbitrary_command(self) -> None:
        value = copy.deepcopy(self.workflow)
        value["steps"][1]["role"] = "research/worker"
        self.assert_blocked("ACTION_KIND_MISMATCH", value)
        value["steps"][1]["command"] = "RESUME"
        self.assert_blocked("ACTION_INVALID", value)

    def test_configuration_content_and_recipe_are_bound(self) -> None:
        value = copy.deepcopy(self.template)
        value["project"] = "changed"
        self.write("template.json", value)
        self.assert_blocked("CONFIGURATION_CHANGED")
        self.write("template.json", self.template)
        self.context.catalogs["research-platform"]["roles"][0]["recipes"] = [
            "other.json"
        ]
        self.assert_blocked("RECIPE_INVALID")

    def test_source_and_executor_binding_are_required(self) -> None:
        value = copy.deepcopy(self.workflow)
        del value["nodes"]["node-a"]["source_roots"]["research-platform"]
        self.assert_blocked("SOURCE_BINDING_REQUIRED", value)
        self.write("binding.json", {"kind": "ssh"})
        self.assert_blocked("EXECUTOR_MISMATCH")

    def test_candidate_cannot_be_used_in_deployment_mode(self) -> None:
        value = copy.deepcopy(self.workflow)
        value["mode"] = "deployment"
        self.assert_blocked("SOURCE_ADMISSION_REQUIRED", value)

    def test_private_input_permissions_and_symlinks_are_refused(self) -> None:
        self.template_file.chmod(0o644)
        self.assert_blocked("PRIVATE_PERMISSIONS_REQUIRED")
        self.template_file.chmod(0o600)
        link = self.root / "linked-template.json"
        link.symlink_to(self.template_file)
        value = copy.deepcopy(self.workflow)
        value["configurations"]["config:owner"] = str(link)
        self.assert_blocked("LINK_REFUSED", value)

    @staticmethod
    def response(
        plan: subject.Plan,
        step: dict,
        action: str,
        configuration: str | None,
        evidence: Path,
    ) -> dict:
        if action == "plan":
            return {"status": "OWNER_COMPOSE_PLANNED", "configuration_sha256": "d" * 64}
        return {
            "status": (
                "OWNER_TASK_COMPLETED" if action == "task" else "OWNER_ROLE_RUNNING"
            )
        }

    def test_apply_orders_steps_then_observes_current_runtime(self) -> None:
        with mock.patch.object(
            subject, "owner_call", side_effect=self.response
        ) as invoke:
            result = subject.run_plan(self.plan(), self.root / "controller")
        self.assertEqual(
            [(row.args[1]["id"], row.args[2]) for row in invoke.call_args_list],
            [
                ("migration", "plan"),
                ("migration", "task"),
                ("worker", "plan"),
                ("worker", "start"),
                ("worker", "status"),
            ],
        )
        self.assertFalse(result["full_platform_e2e_verified"])
        self.assertFalse(result["owner_readiness_verified"])

    def test_failed_dependency_stops_before_dependent_side_effect(self) -> None:
        def failure(
            plan: subject.Plan,
            step: dict,
            action: str,
            configuration: str | None,
            evidence: Path,
        ) -> dict:
            if action == "task":
                raise subject.WorkflowError("PLATFORM_WORKFLOW_OWNER_STEP_FAILED")
            return self.response(plan, step, action, configuration, evidence)

        with mock.patch.object(
            subject, "owner_call", side_effect=failure
        ) as invoke, self.assertRaisesRegex(subject.WorkflowError, "STEP_FAILED"):
            subject.run_plan(self.plan(), self.root / "controller")
        self.assertEqual(
            {row.args[1]["id"] for row in invoke.call_args_list}, {"migration"}
        )

    def test_observation_never_executes_tasks_or_start(self) -> None:
        with mock.patch.object(
            subject, "owner_call", side_effect=self.response
        ) as invoke:
            result = subject.run_plan(
                self.plan(), self.root / "controller", observe_only=True
            )
        self.assertEqual(
            [row.args[2] for row in invoke.call_args_list], ["plan", "status"]
        )
        self.assertEqual(result["status"], "PREPARED_WORKFLOW_OBSERVED")

    def test_drift_refuses_existing_controller_scope_before_owner_calls(self) -> None:
        state = self.root / "controller"
        with mock.patch.object(subject, "owner_call", side_effect=self.response):
            subject.run_plan(self.plan(), state)
        changed = copy.deepcopy(self.workflow)
        changed["deployment_id"] = str(uuid.uuid4())
        with mock.patch.object(subject, "owner_call") as invoke, self.assertRaisesRegex(
            subject.WorkflowError, "EXISTING_PLAN_CHANGED"
        ):
            subject.run_plan(self.plan(changed), state)
        invoke.assert_not_called()

    def test_linked_state_parent_is_refused_before_writing(self) -> None:
        target = self.root / "unrelated"
        target.mkdir()
        link = self.root / "state-link"
        link.symlink_to(target, target_is_directory=True)
        with mock.patch.object(subject, "owner_call") as invoke, self.assertRaisesRegex(
            subject.WorkflowError, "LINK_REFUSED"
        ):
            subject.run_plan(self.plan(), link / "new-state")
        self.assertEqual(list(target.iterdir()), [])
        invoke.assert_not_called()

    def test_mutating_operation_identity_is_stable_and_observation_is_fresh(
        self,
    ) -> None:
        plan = self.plan()
        evidence = self.root / "attempt"
        evidence.mkdir(mode=0o700)
        requests = []

        def sdk(plan: subject.Plan, value: dict, evidence: Path) -> dict:
            if value["action"] == "pack":
                return {"manifest": {}}
            if value["action"] == "deliver":
                return {
                    "status": "ARTIFACT_MATERIALIZED",
                    "path": str(self.root / "delivered"),
                }
            requests.append(value["request"])
            return {
                "status": "COMMAND_SUCCEEDED",
                "owner_result": {"status": "OWNER_ROLE_RUNNING"},
            }

        with mock.patch.object(subject, "sdk", side_effect=sdk):
            for action in ("start", "start", "plan", "plan"):
                subject.owner_call(plan, plan.steps[-1], action, "d" * 64, evidence)
        self.assertEqual(requests[0], requests[1])
        self.assertNotEqual(requests[2]["operation"], requests[3]["operation"])
        self.assertNotEqual(
            requests[0]["source_root"], str(plan.context.roots["research-platform"])
        )

    def test_unknown_owner_outcome_requires_reconciliation(self) -> None:
        plan = self.plan()
        evidence = self.root / "attempt"
        evidence.mkdir(mode=0o700)

        def sdk(plan: subject.Plan, value: dict, evidence: Path) -> dict:
            if value["action"] == "pack":
                return {"manifest": {}}
            if value["action"] == "deliver":
                return {
                    "status": "ARTIFACT_MATERIALIZED",
                    "path": str(self.root / "delivered"),
                }
            return {"status": "RESULT_UNKNOWN"}

        with mock.patch.object(subject, "sdk", side_effect=sdk), self.assertRaisesRegex(
            subject.WorkflowError, "RECONCILIATION_REQUIRED"
        ):
            subject.owner_call(plan, plan.steps[-1], "start", "d" * 64, evidence)


if __name__ == "__main__":
    unittest.main()
