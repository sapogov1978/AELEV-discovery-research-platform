"""Protect prepared workflow admission, replay and fail-closed dependencies."""

from __future__ import annotations

import copy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import subprocess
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

    def use_preparations(self) -> None:
        self.environment = self.root / "private-input.env"
        self.environment.write_bytes(b"ENDPOINT=https://explicit-host.example:18443\n")
        self.environment.chmod(0o600)
        self.env_hash = subject.preflight.sha(self.environment)
        workspace = self.root / "artifacts/workspace"
        self.template.update(
            project_directory=str(workspace),
            env_file=str(workspace / ".env"),
            inputs={str(workspace / ".env"): self.env_hash},
        )
        self.write("template.json", self.template)
        checksum = "sha256:" + subject.preflight.sha(self.template_file)
        self.context.inventory["instances"][0]["configuration_sha256"] = checksum
        self.workflow["steps"][1]["configuration_sha256"] = checksum
        for role in self.context.catalogs["research-platform"]["roles"]:
            role["owner"] = "."
        executor = self.context.roots["infrastructure"] / "tools/owner_prepare.py"
        executor.parent.mkdir(parents=True)
        executor.write_text("# pinned preparation fixture\n")
        self.context.manifests["infrastructure"]["files"]["tools/owner_prepare.py"] = {
            "sha256": subject.preflight.sha(executor)
        }
        self.workflow["preparations"] = {
            "config:owner": {
                "node": "node-a",
                "role": "research/worker",
                "environment_file": str(self.environment),
            }
        }
        self.prepared = {
            "status": "OWNER_CONFIGURATION_PREPARED",
            "workspace_sha256": "a" * 64,
            "public_files_sha256": "b" * 64,
            "environment_sha256": self.env_hash,
        }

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

    def test_unpublished_source_cannot_enter_deployment_before_node_access(
        self,
    ) -> None:
        self.context.lock["sources"][0].update(
            admission_status="SOURCE_RELEASE_CANDIDATE", archive_url=None
        )
        value = copy.deepcopy(self.workflow)
        value["mode"] = "deployment"
        with mock.patch.object(subject, "node_bindings") as bindings:
            self.assert_blocked("SOURCE_ADMISSION_REQUIRED", value)
        bindings.assert_not_called()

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

    def test_prepare_only_cannot_start_runtime_or_execute_migration(self) -> None:
        self.use_preparations()
        with mock.patch.object(
            subject, "configuration_call", return_value=self.prepared
        ) as preparation, mock.patch.object(subject, "owner_call") as owner:
            result = subject.run_plan(
                self.plan(), self.root / "controller", prepare_only=True
            )
        owner.assert_not_called()
        self.assertEqual(preparation.call_args.args[1:3], ("config:owner", "prepare"))
        self.assertEqual(result["status"], "OWNER_WORKSPACES_PREPARED")
        self.assertEqual(result["steps"], [])
        self.assertFalse(result["ready_to_start"])
        self.assertFalse(result["queue_resume_issued"])

    def test_apply_revalidates_workspace_before_each_owner_step(self) -> None:
        self.use_preparations()
        events = []

        def preparation(plan, reference, action, evidence):
            events.append("workspace:" + action)
            return self.prepared

        def owner(plan, step, action, configuration, evidence):
            events.append(step["id"] + ":" + action)
            return self.response(plan, step, action, configuration, evidence)

        with mock.patch.object(
            subject, "configuration_call", side_effect=preparation
        ), mock.patch.object(subject, "owner_call", side_effect=owner):
            subject.run_plan(self.plan(), self.root / "controller")
        self.assertEqual(
            events,
            [
                "workspace:status",
                "migration:plan",
                "migration:task",
                "workspace:status",
                "worker:plan",
                "worker:start",
                "worker:status",
            ],
        )

    def test_workspace_drift_blocks_owner_effects(self) -> None:
        self.use_preparations()
        with mock.patch.object(
            subject,
            "configuration_call",
            side_effect=subject.WorkflowError("OWNER_PREPARE_WORKSPACE_DRIFT"),
        ), mock.patch.object(subject, "owner_call") as owner:
            with self.assertRaisesRegex(subject.WorkflowError, "WORKSPACE_DRIFT"):
                subject.run_plan(self.plan(), self.root / "controller")
        owner.assert_not_called()

    def test_changed_private_env_after_compile_blocks_before_metadata_delivery(
        self,
    ) -> None:
        self.use_preparations()
        plan = self.plan()
        self.environment.write_text("ENDPOINT=https://changed.example:19443\n")
        with mock.patch.object(subject, "configuration_call") as preparation:
            with self.assertRaisesRegex(
                subject.WorkflowError, "PREPARATION_ENV_CHANGED"
            ):
                subject.run_plan(plan, self.root / "controller", prepare_only=True)
        preparation.assert_not_called()
        self.assertFalse((self.root / "controller").exists())

    def test_preparation_requires_complete_coverage_and_new_executor(self) -> None:
        self.use_preparations()
        saved = self.workflow["preparations"]
        self.workflow["preparations"] = {}
        self.assert_blocked("PREPARATION_COVERAGE_INCOMPLETE")
        self.workflow["preparations"] = saved
        self.context.manifests["infrastructure"]["files"].pop("tools/owner_prepare.py")
        self.assert_blocked("OWNER_PREPARER_RELEASE_REQUIRED")

    def test_metadata_roots_cannot_pollute_source_generation(self) -> None:
        self.workflow["nodes"]["node-a"]["artifact_root"] = str(
            self.context.roots["research-platform"] / "private-inputs"
        )
        self.assert_blocked("TECHNICAL_ROOT_INSIDE_SOURCE")

    def test_preparation_cannot_share_workspace_with_another_owner(self) -> None:
        self.use_preparations()
        self.context.catalogs["research-platform"]["roles"].append(
            {
                "id": "other",
                "owner": "other",
                "recipes": ["other/compose.json"],
                "kind": "runtime",
            }
        )
        self.workflow["preparations"]["config:owner"]["role"] = "research/other"
        self.assert_blocked("PREPARATION_OWNER_MISMATCH")

    def test_configuration_bridge_binds_env_and_uses_fresh_status_observations(
        self,
    ) -> None:
        self.use_preparations()
        plan = self.plan()
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        requests = []

        def sdk(plan, value, evidence):
            if value["action"] == "pack":
                return {"manifest": {}}
            if value["action"] == "deliver":
                return {
                    "status": "ARTIFACT_MATERIALIZED",
                    "path": str(self.root / "delivered"),
                }
            requests.append(value["request"])
            return {"status": "COMMAND_SUCCEEDED", "owner_result": self.prepared}

        with mock.patch.object(subject, "sdk", side_effect=sdk):
            for action in ("prepare", "prepare", "status", "status"):
                self.assertEqual(
                    subject.configuration_call(plan, "config:owner", action, evidence),
                    self.prepared,
                )
        self.assertEqual(requests[0], requests[1])
        self.assertNotEqual(requests[2]["operation"], requests[3]["operation"])
        self.assertEqual(requests[0]["procedure"], "owner-prepare")
        self.assertIn(self.env_hash, requests[0]["inputs"].values())
        self.assertEqual(requests[2]["arguments"][0], "status")

    def test_unknown_preparation_is_not_retried(self) -> None:
        self.use_preparations()
        plan = self.plan()
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)

        def sdk(plan, value, evidence):
            if value["action"] == "pack":
                return {"manifest": {}}
            if value["action"] == "deliver":
                return {
                    "status": "ARTIFACT_MATERIALIZED",
                    "path": str(self.root / "delivered"),
                }
            return {"status": "INTENT"}

        with mock.patch.object(subject, "sdk", side_effect=sdk) as calls:
            with self.assertRaisesRegex(
                subject.WorkflowError, "PREPARATION_RECONCILIATION_REQUIRED"
            ):
                subject.configuration_call(plan, "config:owner", "prepare", evidence)
        self.assertEqual(
            sum(c.args[1]["action"] == "execute" for c in calls.call_args_list), 1
        )

    def use_private_files(self) -> Path:
        self.use_preparations()
        source = self.root / "selected-private-key"
        source.write_bytes(b"synthetic-private-bytes\x00\xff\n")
        source.chmod(0o600)
        self.workflow["preparations"]["config:owner"]["private_files"] = {
            "secrets/client/key": {
                "source": str(source),
                "sha256": subject.preflight.sha(source),
                "mode": 0o640,
            }
        }
        return source

    def test_private_drift_after_compile_blocks_all_delivery_and_state(self) -> None:
        source = self.use_private_files()
        plan = self.plan()
        source.write_bytes(b"changed after compile")
        with mock.patch.object(subject, "sdk") as calls:
            with self.assertRaisesRegex(subject.WorkflowError, "PRIVATE_INPUT_CHANGED"):
                subject.run_plan(plan, self.root / "controller", prepare_only=True)
        calls.assert_not_called()
        self.assertFalse((self.root / "controller").exists())

    def test_private_file_scope_modes_collisions_and_public_overwrite_are_blocked(
        self,
    ) -> None:
        self.use_private_files()
        selected = self.workflow["preparations"]["config:owner"]
        original = copy.deepcopy(selected["private_files"])
        for name, mode in (
            ("../key", 0o600),
            ("config/key", 0o600),
            ("secrets/key", 0o644),
            ("secrets/key", True),
        ):
            selected["private_files"] = {
                name: {**next(iter(original.values())), "mode": mode}
            }
            self.assert_blocked("PRIVATE_FILE_INVALID")
        selected["private_files"] = original
        selected["private_files"]["secrets/client"] = next(iter(original.values()))
        self.assert_blocked("PRIVATE_FILE_COLLISION")
        selected["private_files"] = original
        self.context.manifests["research-platform"]["files"]["secrets/client/key"] = {
            "sha256": "a" * 64
        }
        self.assert_blocked("PRIVATE_FILE_COLLISION")

    def test_private_file_sources_must_remain_private_and_bounded(self) -> None:
        source = self.use_private_files()
        source.chmod(0o640)
        self.assert_blocked("PRIVATE_PERMISSIONS_REQUIRED")
        source.chmod(0o600)
        source.write_bytes(b"x" * (1024**2 + 1))
        self.assert_blocked("PRIVATE_INPUT_CHANGED")

    def test_private_bridge_delivers_only_approved_bytes_with_exact_pins(self) -> None:
        source = self.use_private_files()
        checksum = subject.preflight.sha(source)
        plan = self.plan()
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        packages = []
        requests = []

        def sdk(plan, value, evidence):
            if value["action"] == "pack":
                packages.append(value)
                return {"manifest": {}}
            if value["action"] == "deliver":
                return {
                    "status": "ARTIFACT_MATERIALIZED",
                    "path": str(self.root / "delivered"),
                }
            requests.append(value["request"])
            return {"status": "COMMAND_SUCCEEDED", "owner_result": self.prepared}

        with mock.patch.object(subject, "sdk", side_effect=sdk):
            subject.configuration_call(plan, "config:owner", "prepare", evidence)
        self.assertEqual(packages[0]["files"], ["initial.env", "private-0"])
        self.assertEqual(
            (Path(packages[0]["root"]) / "private-0").read_bytes(), source.read_bytes()
        )
        definition = json.loads(
            (Path(packages[1]["root"]) / "definition.json").read_text()
        )
        self.assertEqual(
            definition["private_files"],
            {
                "secrets/client/key": {
                    "source": str(self.root / "delivered/private-0"),
                    "mode": 0o640,
                }
            },
        )
        self.assertEqual(
            requests[0]["inputs"][str(self.root / "delivered/private-0")], checksum
        )

    def use_gates(self, *, http: bool = False) -> None:
        self.context.inventory["mode"] = "local"
        gate = {"kind": "docker-health", "timeout_seconds": 5, "interval_seconds": 1}
        if http:
            self.context.inventory["instances"][0]["endpoints"] = [
                {
                    "name": "operator",
                    "protocol": "http",
                    "url": "http://127.0.0.1:18080/",
                }
            ]
            gate = {
                "kind": "http",
                "timeout_seconds": 5,
                "interval_seconds": 1,
                "request_timeout_seconds": 1,
                "endpoint": "operator",
                "path": "/readyz",
                "tls": None,
                "body": {"kind": "json", "expected": {"status": "ready"}},
            }
        self.workflow["gates"] = {"worker-a": gate}
        self.workflow["steps"].append(
            {**self.workflow["steps"][1], "id": "after-ready", "needs": ["worker"]}
        )

    def use_awaits(self) -> None:
        self.use_gates()
        node = copy.deepcopy(self.context.inventory["nodes"][0])
        node["id"] = "node-b"
        self.context.inventory["nodes"].append(node)
        self.workflow["nodes"]["node-b"] = copy.deepcopy(
            self.workflow["nodes"]["node-a"]
        )
        self.context.inventory["instances"].append(
            {
                **self.context.inventory["instances"][0],
                "id": "worker-b",
                "node": "node-b",
            }
        )
        self.workflow["gates"]["worker-b"] = dict(self.workflow["gates"]["worker-a"])
        self.workflow["steps"].append(
            {
                "id": "peer",
                "action": "start",
                "instance": "worker-b",
                "needs": ["migration"],
            }
        )
        self.workflow["steps"].append(
            {
                "id": "cluster-ready",
                "action": "await",
                "instances": ["worker-a", "worker-b"],
                "needs": ["worker", "peer"],
            }
        )
        self.workflow["steps"][2]["needs"] = ["cluster-ready"]

    def test_await_starts_peers_on_their_own_nodes_before_any_gate(self) -> None:
        self.use_awaits()
        plan = self.plan()
        events = []
        started = set()

        def owner(plan, step, action, configuration, evidence, **kwargs):
            events.append((step["id"], action, step["node"]))
            if action == "plan":
                return {
                    "status": "OWNER_COMPOSE_PLANNED",
                    "configuration_sha256": "a" * 64,
                }
            if action == "task":
                return {"status": "OWNER_TASK_COMPLETED"}
            if action == "start":
                started.add(step["instance"])
            return {"status": "OWNER_ROLE_RUNNING", "health": "healthy"}

        def gate(plan, step, configuration, projection, evidence, **kwargs):
            self.assertEqual(started, {"worker-a", "worker-b"})
            events.append((step["id"], "gate", step["node"]))
            return {"status": "DECLARED_GATE_PASSED"}, projection

        with mock.patch.object(
            subject, "owner_call", side_effect=owner
        ), mock.patch.object(subject, "run_gate", side_effect=gate):
            result = subject.run_plan(plan, self.root / "state")
        first_gate = next(i for i, event in enumerate(events) if event[1] == "gate")
        self.assertTrue(
            all(
                events.index(event) < first_gate
                for event in events
                if event[1] == "start"
            )
        )
        self.assertGreater(events.index(("after-ready", "task", "node-a")), first_gate)
        barrier = next(row for row in result["steps"] if row["action"] == "await")
        self.assertEqual(
            [row["node"] for row in barrier["members"]], ["node-a", "node-b"]
        )
        self.assertTrue(result["declared_runtime_gates_verified"])

    def test_await_requires_full_unique_known_runtime_coverage_and_gates(self) -> None:
        self.use_awaits()
        for members, code in [
            (["worker-a"], "AWAIT_COVERAGE_INCOMPLETE"),
            (["missing"], "AWAIT_COVERAGE_INVALID"),
            (["worker-a", "worker-a"], "AWAIT_INVALID"),
            ([], "AWAIT_INVALID"),
        ]:
            value = copy.deepcopy(self.workflow)
            value["steps"][-1]["instances"] = members
            self.assert_blocked(code, value)
        value = copy.deepcopy(self.workflow)
        value["steps"].append({**value["steps"][-1], "id": "second-barrier"})
        self.assert_blocked("AWAIT_COVERAGE_INVALID", value)
        value = copy.deepcopy(self.workflow)
        del value["gates"]
        self.assert_blocked("AWAIT_GATES_REQUIRED", value)

    def test_await_must_transitively_follow_every_member_start(self) -> None:
        self.use_awaits()
        self.workflow["steps"][-1]["needs"] = ["worker"]
        self.assert_blocked("AWAIT_START_DEPENDENCY_REQUIRED")
        self.workflow["steps"][-1]["needs"] = ["peer"]
        self.workflow["steps"][-2]["needs"] = ["worker"]
        self.assertEqual(self.plan().steps[-1]["id"], "after-ready")

    def test_await_unknown_or_nonrunning_member_blocks_dependents_without_retry(
        self,
    ) -> None:
        self.use_awaits()
        plan = self.plan()
        for failure in ("missing", "unknown"):
            starts = []
            tasks = []
            status_counts = {}

            def owner(plan, step, action, configuration, evidence, **kwargs):
                if action == "plan":
                    return {
                        "status": "OWNER_COMPOSE_PLANNED",
                        "configuration_sha256": "a" * 64,
                    }
                if action == "task":
                    tasks.append(step["id"])
                    return {"status": "OWNER_TASK_COMPLETED"}
                if action == "start":
                    starts.append(step["instance"])
                if action == "status":
                    status_counts[step["id"]] = status_counts.get(step["id"], 0) + 1
                    if step["id"] == "worker" and status_counts[step["id"]] == 2:
                        if failure == "unknown":
                            raise subject.WorkflowError("NODE_RESULT_UNKNOWN")
                        return {"status": "OWNER_ROLE_MISSING"}
                return {"status": "OWNER_ROLE_RUNNING", "health": "healthy"}

            with self.subTest(failure=failure), mock.patch.object(
                subject, "owner_call", side_effect=owner
            ):
                with self.assertRaisesRegex(
                    subject.WorkflowError, "NOT_RUNNING|RESULT_UNKNOWN"
                ):
                    subject.run_plan(plan, self.root / ("state-" + failure))
            self.assertEqual(starts, ["worker-a", "worker-b"])
            self.assertEqual(tasks, ["migration"])

    def test_await_observation_does_not_start_tasks_or_wait(self) -> None:
        self.use_awaits()
        plan = self.plan()

        def owner(plan, step, action, configuration, evidence, **kwargs):
            self.assertIn(action, {"plan", "status"})
            return (
                {"status": "OWNER_COMPOSE_PLANNED", "configuration_sha256": "a" * 64}
                if action == "plan"
                else {"status": "OWNER_ROLE_RUNNING", "health": "starting"}
            )

        with mock.patch.object(
            subject, "owner_call", side_effect=owner
        ), mock.patch.object(subject.time, "sleep") as sleep:
            with self.assertRaisesRegex(subject.WorkflowError, "GATE_NOT_READY"):
                subject.run_plan(plan, self.root / "observation", observe_only=True)
        sleep.assert_not_called()

    def test_gate_waits_for_current_health_before_dependent_task(self) -> None:
        self.use_gates()
        plan = self.plan()
        events = []
        status_calls = 0

        def owner(plan, step, action, configuration, evidence, **kwargs):
            nonlocal status_calls
            events.append((step["id"], action))
            if action == "plan":
                return {
                    "status": "OWNER_COMPOSE_PLANNED",
                    "configuration_sha256": "a" * 64,
                }
            if action == "task":
                return {"status": "OWNER_TASK_COMPLETED"}
            if action == "status":
                status_calls += 1
            return {
                "status": "OWNER_ROLE_RUNNING",
                "health": "healthy" if status_calls > 1 else "starting",
            }

        with mock.patch.object(
            subject, "owner_call", side_effect=owner
        ), mock.patch.object(subject.time, "sleep"):
            result = subject.run_plan(plan, self.root / "controller")
        self.assertEqual(
            events[-2:], [("after-ready", "plan"), ("after-ready", "task")]
        )
        self.assertEqual(status_calls, 2)
        worker = result["steps"][1]
        self.assertEqual(worker["owner_result"]["health"], "healthy")
        self.assertEqual(worker["gate"]["observations"], 2)
        self.assertTrue(result["declared_runtime_gates_verified"])
        self.assertFalse(result["owner_readiness_verified"])

    def test_gate_unhealthy_or_absent_healthcheck_blocks_dependent_task(self) -> None:
        self.use_gates()
        plan = self.plan()
        for health, code in (
            ("unhealthy", "PROCESS_UNHEALTHY"),
            (None, "HEALTHCHECK_REQUIRED"),
        ):
            events = []

            def owner(plan, step, action, configuration, evidence):
                events.append(step["id"])
                if action == "plan":
                    return {
                        "status": "OWNER_COMPOSE_PLANNED",
                        "configuration_sha256": "a" * 64,
                    }
                if action == "task":
                    return {"status": "OWNER_TASK_COMPLETED"}
                return {"status": "OWNER_ROLE_RUNNING", "health": health}

            with mock.patch.object(subject, "owner_call", side_effect=owner):
                with self.assertRaisesRegex(subject.WorkflowError, code):
                    subject.run_plan(plan, self.root / ("state-" + str(health)))
            self.assertNotIn("after-ready", events)

    def test_observation_neither_waits_nor_starts_when_gate_is_not_ready(self) -> None:
        self.use_gates()
        plan = self.plan()

        def owner(plan, step, action, configuration, evidence):
            self.assertNotIn(action, {"start", "task"})
            return (
                {"status": "OWNER_COMPOSE_PLANNED", "configuration_sha256": "a" * 64}
                if action == "plan"
                else {"status": "OWNER_ROLE_RUNNING", "health": "starting"}
            )

        with mock.patch.object(
            subject, "owner_call", side_effect=owner
        ), mock.patch.object(subject.time, "sleep") as sleeps:
            with self.assertRaisesRegex(subject.WorkflowError, "GATE_NOT_READY"):
                subject.run_plan(plan, self.root / "controller", observe_only=True)
        sleeps.assert_not_called()

    def test_http_gate_retries_only_read_only_probe_and_retains_deadline(self) -> None:
        self.use_gates(http=True)
        plan = self.plan()
        step = plan.steps[1]
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        initial = {"status": "OWNER_ROLE_RUNNING", "health": "healthy"}
        replies = [
            subprocess.CompletedProcess([], 0, json.dumps(value).encode(), b"")
            for value in (
                {
                    "status": "NOT_READY",
                    "code": "PLATFORM_GATE_HTTP_NOT_READY",
                    "response_status": 503,
                },
                {
                    "status": "READY",
                    "code": "PLATFORM_GATE_VERIFIED",
                    "response_status": 200,
                },
            )
        ]
        with mock.patch.object(
            subject.subprocess, "run", side_effect=replies
        ) as probes, mock.patch.object(
            subject, "owner_call", return_value=initial
        ) as owner, mock.patch.object(
            subject.time, "sleep"
        ):
            outcome, current = subject.run_gate(
                plan, step, "a" * 64, initial, evidence, observe_only=False
            )
        self.assertEqual(outcome["observations"], 2)
        self.assertEqual(current, initial)
        self.assertEqual(owner.call_args.args[2], "status")
        self.assertIn("deadline", owner.call_args.kwargs)
        self.assertTrue(
            all(0 < c.kwargs["timeout"] <= 1.5 for c in probes.call_args_list)
        )

    def test_http_probe_deadline_does_not_turn_into_owner_restart(self) -> None:
        self.use_gates(http=True)
        plan = self.plan()
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        with mock.patch.object(
            subject.subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 1)
        ), mock.patch.object(subject, "owner_call") as owner:
            with self.assertRaisesRegex(subject.WorkflowError, "GATE_NOT_READY"):
                subject.run_gate(
                    plan,
                    plan.steps[1],
                    "a" * 64,
                    {"status": "OWNER_ROLE_RUNNING"},
                    evidence,
                    observe_only=True,
                )
        owner.assert_not_called()

    def test_gate_coverage_and_changed_helper_are_checked_before_state(self) -> None:
        self.use_gates()
        saved = self.workflow["gates"]
        self.workflow["gates"] = {}
        self.assert_blocked("GATE_COVERAGE_INCOMPLETE")
        self.workflow["gates"] = saved
        plan = self.plan()
        original = subject.preflight.sha
        with mock.patch.object(
            subject.preflight,
            "sha",
            side_effect=lambda p: (
                "0" * 64 if p == Path(subject.readiness.__file__) else original(p)
            ),
        ), mock.patch.object(subject, "owner_call") as owner:
            with self.assertRaisesRegex(subject.WorkflowError, "PLAN_INPUT_CHANGED"):
                subject.run_plan(plan, self.root / "controller")
        owner.assert_not_called()
        self.assertFalse((self.root / "controller").exists())

    def test_unknown_observation_interrupts_gate_without_retry(self) -> None:
        self.use_gates()
        plan = self.plan()
        with mock.patch.object(
            subject,
            "owner_call",
            side_effect=subject.WorkflowError("SDK_UNKNOWN_RECONCILE_BEFORE_RETRY"),
        ) as owner, mock.patch.object(subject.time, "sleep"):
            with self.assertRaisesRegex(
                subject.WorkflowError, "RECONCILE_BEFORE_RETRY"
            ):
                subject.run_gate(
                    plan,
                    plan.steps[1],
                    "a" * 64,
                    {"status": "OWNER_ROLE_RUNNING", "health": "starting"},
                    self.root,
                    observe_only=False,
                )
        self.assertEqual(owner.call_count, 1)

    def test_gate_deadline_cannot_be_applied_to_a_mutating_owner_call(self) -> None:
        self.use_gates()
        plan = self.plan()
        with mock.patch.object(subject, "sdk") as sdk:
            with self.assertRaisesRegex(
                subject.WorkflowError, "GATE_OBSERVATION_REQUIRED"
            ):
                subject.owner_call(
                    plan,
                    plan.steps[1],
                    "start",
                    "a" * 64,
                    self.root,
                    deadline=subject.time.monotonic() + 5,
                )
        sdk.assert_not_called()


if __name__ == "__main__":
    unittest.main()
