"""Host assembly boundaries; source/signature/node I/O are explicit unit doubles."""

from __future__ import annotations

import copy
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any
import unittest
from unittest import mock
import uuid

import platform_assembly as subject
import platform_build as build
import platform_workflow as workflow

CHECK_PLACEMENT = subject.check_placement


class AssemblyTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        self.inputs = self.root / "owner-inputs"
        self.inputs.mkdir(mode=0o700)
        self.roots = {
            name: self.root / ("source-" + name)
            for name in ("infrastructure", "research-platform")
        }
        for root in self.roots.values():
            root.mkdir()
        self.image = "sha256:" + "1" * 64
        self.built_image = "sha256:" + "2" * 64
        self.binding = self.write("binding.json", {"kind": "local"})
        self.lock = self.write("lock.json", {"unit": "preflight boundary"})
        self.sources = self.write(
            "sources.json",
            {name: {"root": str(path)} for name, path in self.roots.items()},
        )
        self.cosign = self.write("cosign", b"unit executable is never invoked\n")
        self.inventory_path = self.root / "base-inventory.json"
        self.spec_path = self.root / "assembly.json"
        self.args = subject.Arguments(
            lock=self.lock,
            sources=self.sources,
            inventory=self.inventory_path,
            cosign=self.cosign,
            assembly=self.spec_path,
            output=self.root / "bundle",
        )
        self.scope = ExitStack()
        self.addCleanup(self.scope.close)
        self.load = self.scope.enter_context(
            mock.patch.object(workflow, "load_context", side_effect=self.load_context)
        )
        self.scope.enter_context(
            mock.patch.object(
                subject.preflight,
                "verify_source",
                side_effect=lambda pin, _: (self.roots[pin["id"]], {}),
            )
        )
        self.scope.enter_context(
            mock.patch.object(
                workflow.bootstrap,
                "definitions",
                side_effect=self.bootstrap_definitions,
            )
        )
        self.observe = self.scope.enter_context(
            mock.patch.object(
                build,
                "run_plan",
                side_effect=AssertionError("Unexpected node observation"),
            )
        )
        self.sdk = self.scope.enter_context(
            mock.patch.object(
                workflow,
                "sdk",
                side_effect=AssertionError("No runtime/node effects in assembly tests"),
            )
        )
        self.placement = self.scope.enter_context(
            mock.patch.object(subject, "check_placement")
        )
        self.make_scope()

    def write(self, relative: str, value: Any) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        body = value if isinstance(value, bytes) else json.dumps(value).encode() + b"\n"
        path.write_bytes(body)
        path.chmod(0o600)
        return path

    def owner_file(self, relative: str, body: bytes) -> dict[str, str]:
        path = self.write("owner-inputs/" + relative, body)
        return {"path": str(path), "sha256": hashlib.sha256(body).hexdigest()}

    def public(self, source: str, relative: str, body: bytes) -> None:
        path = self.roots[source] / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.chmod(0o644)

    def role(self, source: str, identity: str, owner: str, kind: str) -> dict[str, Any]:
        role = {
            "id": identity,
            "owner": owner,
            "kind": kind,
            "opaque": False,
            "local_state": False,
            "credentials_required": True,
            "recipes": [owner + "/compose.yml"],
            "configuration_variables": [
                "AELEV_FIXTURE_IMAGE",
                "AELEV_FIXTURE_COMPOSE_PROJECT",
                "AELEV_FIXTURE_ENDPOINT",
            ],
        }
        self.catalogs[source]["roles"].append(role)
        return role

    def config(self, identity: str, role: str, owner: str) -> dict[str, Any]:
        project = "assembly-" + identity
        env = self.owner_file(
            identity + ".env",
            (
                "AELEV_FIXTURE_COMPOSE_PROJECT=" + project + "\n"
                "AELEV_FIXTURE_ENDPOINT=https://peer.example:18443\n"
            ).encode(),
        )
        evidence = self.owner_file(
            identity + ".txt", ("private fixture " + identity).encode()
        )
        return {
            "project": project,
            "workspace": str(self.root / "artifacts" / identity),
            "recipes": [owner + "/compose.yml"],
            "environment_file": env,
            "private_files": {
                "secrets/evidence.txt": {
                    "source": evidence["path"],
                    "sha256": evidence["sha256"],
                    "mode": 0o600,
                }
            },
            "image_bindings": {"AELEV_FIXTURE_IMAGE": {"instance": identity}},
            "credentials": [
                {"kind": "identity", "reference": "credential:" + identity}
            ],
            "state": [],
            "endpoints": [],
            "gate": {
                "kind": "docker-health",
                "timeout_seconds": 30,
                "interval_seconds": 1,
            },
            "needs": [],
        }

    def make_scope(self, count: int = 3, *, replica: bool = False) -> None:
        self.catalogs = {
            "infrastructure": {"product": "platform-infrastructure", "roles": []},
            "research-platform": {
                "product": "discovery-research-platform",
                "roles": [],
            },
        }
        self.public(
            "infrastructure",
            "tools/owner_prepare.py",
            b"# fixture owner-prepare source\n",
        )
        self.public(
            "infrastructure", "tools/owner_build.py", b"# fixture owner-build source\n"
        )
        recipe = (
            b"name: ${AELEV_FIXTURE_COMPOSE_PROJECT:?set project}\n"
            b"x-image: ${AELEV_FIXTURE_IMAGE:?set image}\n"
            b"x-endpoint: ${AELEV_FIXTURE_ENDPOINT:?set exact peer}\n"
        )
        for source, owner in (
            ("infrastructure", "spire"),
            ("infrastructure", "infra-owner"),
            ("research-platform", "research-owner"),
        ):
            self.public(source, owner + "/compose.yml", recipe)
        server = self.role("infrastructure", "spire-server", "spire", "runtime")
        rows = [
            {
                "id": "server",
                "role": "platform-infrastructure/" + server["id"],
                "node": "node-a",
                "image": self.image,
                "configuration_ref": "config:old-server",
                "configuration_sha256": "sha256:" + "a" * 64,
                "credentials": [],
                "state": [],
                "endpoints": [],
            }
        ]
        spec_rows = {"server": self.config("server", rows[0]["role"], "spire")}
        for i in range(1, count):
            source = (
                "infrastructure" if count == 105 and i < 57 else "research-platform"
            )
            owner = "infra-owner" if source == "infrastructure" else "research-owner"
            name = f"instance-{i:03}"
            role = self.role(source, "runtime-" + f"{i:03}", owner, "runtime")
            role_name = self.catalogs[source]["product"] + "/" + role["id"]
            rows.append(
                {
                    "id": name,
                    "role": role_name,
                    "node": "node-a",
                    "image": self.image,
                    "configuration_ref": "config:old-" + name,
                    "configuration_sha256": "sha256:" + "a" * 64,
                    "credentials": [],
                    "state": [],
                    "endpoints": [],
                }
            )
            spec_rows[name] = self.config(name, role_name, owner)
        self.research_id = next(
            r["id"]
            for r in rows
            if r["role"].startswith("discovery-research-platform/")
        )
        if replica:
            original = next(r for r in rows if r["id"] == self.research_id)
            rows.append({**copy.deepcopy(original), "id": "replica"})
            spec_rows["replica"] = self.config(
                "replica", original["role"], "research-owner"
            )
        task_role = self.role(
            "research-platform", "migrate", "research-owner", "operation"
        )
        task = self.config(
            "migration-task", "discovery-research-platform/migrate", "research-owner"
        )
        for name in ("credentials", "state", "endpoints", "gate"):
            task.pop(name)
        task.update(
            node="node-a",
            role="discovery-research-platform/" + task_role["id"],
            image={"instance": self.research_id},
        )
        task["image_bindings"] = {"AELEV_FIXTURE_IMAGE": {"instance": self.research_id}}
        bootstrap = self.owner_file(
            "bootstrap.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "registrations": [{"server_instance": "server"}],
                }
            ).encode(),
        )
        self.spec = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "input_root": str(self.inputs),
            "bindings": {
                "operator:local": {
                    "path": str(self.binding),
                    "sha256": subject.preflight.sha(self.binding),
                }
            },
            "nodes": {
                "node-a": {
                    "source_roots": {
                        name: str(path) for name, path in self.roots.items()
                    },
                    "artifact_root": str(self.root / "artifacts"),
                    "journal_root": str(self.root / "journals"),
                    "environment": {},
                }
            },
            "instances": spec_rows,
            "tasks": {"migrate": task},
            "bootstraps": {"config:node-a": {**bootstrap, "needs": ["await.server"]}},
            "barriers": {
                "await.server": {"instances": ["server"], "needs": []},
                "await.runtime": {
                    "instances": [r["id"] for r in rows if r["id"] != "server"],
                    "needs": [],
                },
            },
            "connections": [],
        }
        self.inventory = {
            "schema_version": 1,
            "mode": "local",
            "catalogs": [],
            "nodes": [
                {
                    "id": "node-a",
                    "address": "192.0.2.10",
                    "platform": "linux/arm64",
                    "executor": {"kind": "local", "reference": "operator:local"},
                    "identity": {
                        "server_endpoint": "server:identity",
                        "configuration_ref": "config:node-a",
                        "configuration_sha256": "sha256:" + "a" * 64,
                    },
                }
            ],
            "instances": rows,
            "connections": [],
        }
        manifests = {}
        for source, root in self.roots.items():
            manifests[source] = {
                "files": {
                    str(path.relative_to(root)): {
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
                    }
                    for path in root.rglob("*")
                    if path.is_file()
                }
            }
        self.context = workflow.Context(
            lock={
                "sources": [
                    {"id": name, "admission_status": "SOURCE_RELEASE_CANDIDATE"}
                    for name in self.roots
                ],
                "images": [],
            },
            inventory=self.inventory,
            roots=self.roots,
            manifests=manifests,
            catalogs=self.catalogs,
        )
        self.commit_inputs()

    def commit_inputs(self) -> None:
        self.write("base-inventory.json", self.context.inventory)
        self.write("assembly.json", self.spec)

    def load_context(
        self, lock: Path, sources: Path, inventory: Path, cosign: Path
    ) -> workflow.Context:
        self.assertEqual(
            (lock, sources, cosign), (self.lock, self.sources, self.cosign)
        )
        return replace(
            copy.deepcopy(self.context), inventory=json.loads(inventory.read_bytes())
        )

    def bootstrap_definitions(
        self,
        context: workflow.Context,
        document: dict[str, Any],
        templates: dict[str, Any],
    ) -> dict[str, Any]:
        self.assertEqual(
            set(document["bootstraps"]),
            {
                node["identity"]["configuration_ref"]
                for node in context.inventory["nodes"]
            },
        )
        return {
            node["id"]: {"registrations": [{"server_instance": "server"}]}
            for node in context.inventory["nodes"]
        }

    def run_assembly(self) -> dict[str, Any]:
        self.commit_inputs()
        return subject.assemble(self.args)

    def reject(self, code: str) -> None:
        self.commit_inputs()
        with self.assertRaisesRegex(
            (subject.AssemblyError, workflow.WorkflowError), code
        ):
            subject.assemble(self.args)
        self.assertFalse(self.args.output.exists())
        self.sdk.assert_not_called()

    def test_full_105_runtime_bundle_uses_both_root_contexts_and_existing_compiler(
        self,
    ) -> None:
        self.make_scope(105)
        result = self.run_assembly()
        self.assertEqual(result["runtime_instances"], 105)
        self.assertEqual(result["operation_tasks"], 1)
        self.assertEqual(result["bootstrap_steps"], 1)
        self.assertEqual(self.load.call_count, 2)
        self.assertEqual(
            self.load.call_args_list[1].args[2], self.args.output / "inventory.json"
        )
        final = json.loads((self.args.output / "inventory.json").read_bytes())
        self.assertEqual(len(final["instances"]), 105)
        self.assertTrue(
            all(
                r["configuration_sha256"] != "sha256:" + "a" * 64
                for r in final["instances"]
            )
        )
        self.assertFalse(result["ready_to_start"])
        self.assertFalse(result["full_platform_e2e_verified"])
        self.sdk.assert_not_called()
        self.observe.assert_not_called()

    def test_projected_placement_validates_final_owner_bindings_before_receipts(
        self,
    ) -> None:
        self.run_assembly()
        projected = self.placement.call_args.args[1]
        selected = {row["id"]: row for row in projected["instances"]}
        for name, row in self.spec["instances"].items():
            for field in ("credentials", "state", "endpoints"):
                self.assertEqual(selected[name][field], row[field])
        self.assertEqual(projected["connections"], self.spec["connections"])
        self.assertNotEqual(projected, self.context.inventory)

    def test_unsafe_final_placement_is_rejected_before_node_observation(self) -> None:
        self.enable_build()
        self.placement.side_effect = subject.AssemblyError(
            "PLATFORM_ASSEMBLY_PLACEMENT_CREDENTIAL_REUSED"
        )
        self.reject("PLACEMENT_CREDENTIAL_REUSED")
        self.observe.assert_not_called()

    def placement_boundary(self) -> None:
        self.public(
            "infrastructure", "tools/placement.py", b"# pinned validator fixture\n"
        )
        self.context.manifests["infrastructure"]["files"]["tools/placement.py"] = {
            "sha256": subject.preflight.sha(
                self.roots["infrastructure"] / "tools/placement.py"
            )
        }
        for source, catalog in self.catalogs.items():
            body = json.dumps(catalog).encode()
            self.public(source, "deployment-catalog.json", body)
            self.context.manifests[source]["files"]["deployment-catalog.json"] = {
                "sha256": hashlib.sha256(body).hexdigest()
            }

    def test_pure_placement_calls_pinned_sdk_plan_with_private_snapshot(self) -> None:
        self.placement_boundary()
        snapshots: list[Path] = []

        def validate(
            command: list[str], **options: Any
        ) -> subprocess.CompletedProcess[str]:
            self.assertEqual(command[1:3], ["-I", "-B"])
            self.assertEqual(command[4:6], ["plan", "--inventory"])
            snapshot = Path(command[6])
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(snapshot.read_bytes()), self.context.inventory)
            self.assertEqual(options["env"], subject.preflight.environment())
            self.assertEqual(options["timeout"], 60)
            snapshots.append(snapshot)
            return subprocess.CompletedProcess(
                command, 0, '{"status":"VALIDATED_INVENTORY","ready_to_start":false}'
            )

        with mock.patch.object(subject.subprocess, "run", side_effect=validate):
            CHECK_PLACEMENT(self.context, self.context.inventory, subject.Inputs())
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(snapshots[0].exists())

    def test_pure_placement_rejects_untrusted_diagnostic_and_false_ready_claim(
        self,
    ) -> None:
        self.placement_boundary()
        for code, body in (
            (2, '{"code":"PLACEMENT_CREDENTIAL_REUSED"}'),
            (2, '{"code":"sensitive owner value"}'),
            (0, '{"status":"VALIDATED_INVENTORY","ready_to_start":true}'),
            (2, "not json sensitive owner value"),
        ):
            with self.subTest(body=body), mock.patch.object(
                subject.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], code, body),
            ), self.assertRaisesRegex(
                subject.AssemblyError, r"PLATFORM_ASSEMBLY_PLACEMENT_[A-Z_]+$"
            ) as raised:
                CHECK_PLACEMENT(self.context, self.context.inventory, subject.Inputs())
            self.assertNotIn("sensitive", str(raised.exception))

    def test_pure_placement_rejects_validator_drift_before_process(self) -> None:
        self.placement_boundary()
        self.public("infrastructure", "tools/placement.py", b"# changed validator\n")
        with mock.patch.object(
            subject.subprocess, "run"
        ) as run, self.assertRaisesRegex(
            subject.AssemblyError, "INPUT_DIGEST_MISMATCH"
        ):
            CHECK_PLACEMENT(self.context, self.context.inventory, subject.Inputs())
        run.assert_not_called()

    def test_pure_placement_timeout_has_bounded_failure(self) -> None:
        self.placement_boundary()
        with mock.patch.object(
            subject.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["sensitive diagnostic"], 60),
        ), self.assertRaisesRegex(subject.AssemblyError, "PLACEMENT_VALIDATOR_FAILED$"):
            CHECK_PLACEMENT(self.context, self.context.inventory, subject.Inputs())

    def test_replica_gets_distinct_project_workspace_env_and_identity_references(
        self,
    ) -> None:
        self.make_scope(replica=True)
        self.run_assembly()
        workflow_data = json.loads((self.args.output / "workflow.json").read_bytes())
        templates = [
            json.loads(Path(path).read_bytes())
            for path in workflow_data["configurations"].values()
        ]
        self.assertEqual(
            len({p["project_directory"] for p in templates}), len(templates)
        )
        self.assertEqual(len({p["project"] for p in templates}), len(templates))
        self.assertNotEqual(
            self.spec["instances"]["replica"]["credentials"],
            self.spec["instances"][self.research_id]["credentials"],
        )

    def test_receipt_and_generated_files_are_private_and_hash_bound(self) -> None:
        self.run_assembly()
        receipt = json.loads((self.args.output / "assembly-receipt.json").read_bytes())
        for name, checksum in receipt["files"].items():
            path = self.args.output / name
            self.assertEqual(subject.preflight.sha(path), checksum)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.args.output.stat().st_mode & 0o777, 0o700)

    def test_environment_image_is_resolved_without_fabricating_runtime_values(
        self,
    ) -> None:
        self.run_assembly()
        body = (
            self.args.output / ("instance-" + self.research_id + ".env")
        ).read_text()
        self.assertIn("AELEV_FIXTURE_IMAGE=" + self.image, body)
        self.assertIn("AELEV_FIXTURE_ENDPOINT=https://peer.example:18443", body)
        self.assertNotIn("UNPREPARED", body)

    def test_existing_output_is_neither_overwritten_nor_removed(self) -> None:
        self.args.output.mkdir(mode=0o700)
        marker = self.args.output / "foreign"
        marker.write_text("preserve")
        self.commit_inputs()
        with self.assertRaisesRegex(subject.AssemblyError, "OUTPUT_EXISTS"):
            subject.assemble(self.args)
        self.assertEqual(marker.read_text(), "preserve")

    def test_missing_instance_is_rejected_before_output(self) -> None:
        self.spec["instances"].pop(self.research_id)
        self.reject("INSTANCE_COVERAGE_INCOMPLETE")

    def test_extra_instance_is_rejected_before_output(self) -> None:
        self.spec["instances"]["extra"] = copy.deepcopy(
            self.spec["instances"][self.research_id]
        )
        self.reject("INSTANCE_COVERAGE_INCOMPLETE")

    def test_runtime_project_reuse_is_rejected(self) -> None:
        self.make_scope(replica=True)
        row = self.spec["instances"]["replica"]
        row["project"] = self.spec["instances"][self.research_id]["project"]
        env = self.owner_file(
            "replica-project.env",
            (
                "AELEV_FIXTURE_COMPOSE_PROJECT="
                + row["project"]
                + "\nAELEV_FIXTURE_ENDPOINT=https://peer.example:18443\n"
            ).encode(),
        )
        row["environment_file"] = env
        self.reject("RUNTIME_PROJECT_REUSED")

    def test_workspace_reuse_is_rejected(self) -> None:
        self.spec["tasks"]["migrate"]["workspace"] = self.spec["instances"][
            self.research_id
        ]["workspace"]
        self.reject("WORKSPACE_REUSED")

    def test_unknown_image_alias_is_rejected(self) -> None:
        self.spec["instances"][self.research_id]["image_bindings"][
            "AELEV_FIXTURE_IMAGE"
        ] = {"instance": "unknown"}
        self.reject("IMAGE_ALIAS_UNKNOWN")

    def test_cross_owner_image_alias_is_rejected(self) -> None:
        self.spec["tasks"]["migrate"]["image"] = {"instance": "server"}
        self.reject("IMAGE_ALIAS_BINDING_MISMATCH")

    def test_bootstrap_readiness_predecessor_is_required(self) -> None:
        self.spec["bootstraps"]["config:node-a"]["needs"] = []
        self.reject("BOOTSTRAP_READINESS_DEPENDENCY_REQUIRED")

    def test_bootstrap_cannot_replace_server_readiness_with_unrelated_task(
        self,
    ) -> None:
        self.spec["bootstraps"]["config:node-a"]["needs"] = ["migrate"]
        self.reject("BOOTSTRAP_READINESS_DEPENDENCY_REQUIRED")

    def test_bootstrap_accepts_transitive_server_readiness(self) -> None:
        self.spec["tasks"]["migrate"]["needs"] = ["await.server"]
        self.spec["bootstraps"]["config:node-a"]["needs"] = ["migrate"]
        result = self.run_assembly()
        self.assertEqual(result["runtime_instances"], len(self.spec["instances"]))

    def test_barriers_must_cover_every_runtime(self) -> None:
        self.spec["barriers"]["await.runtime"]["instances"].remove(self.research_id)
        self.reject("BARRIER_COVERAGE_INCOMPLETE")

    def test_cyclic_dependency_is_rejected_before_output(self) -> None:
        self.spec["instances"]["server"]["needs"] = ["await.runtime"]
        self.reject("DEPENDENCY_CYCLE")

    def test_missing_dependency_is_rejected_before_output(self) -> None:
        self.spec["tasks"]["migrate"]["needs"] = ["missing"]
        self.reject("DEPENDENCY_MISSING")

    def test_generated_start_id_collision_is_rejected(self) -> None:
        self.spec["tasks"]["start.server"] = self.spec["tasks"].pop("migrate")
        self.reject("STEP_ID_COLLISION")

    def test_default_candidate_cannot_enter_deployment(self) -> None:
        self.spec["mode"] = "deployment"
        self.reject("SOURCE_ADMISSION_REQUIRED")

    def test_admitted_nonbuild_deployment_uses_existing_compiler_semantics(
        self,
    ) -> None:
        self.spec["mode"] = "deployment"
        for row in self.context.lock["sources"]:
            row["admission_status"] = "RELEASE_ADMITTED"
        result = self.run_assembly()
        self.assertEqual(result["mode"], "deployment")
        self.assertFalse(result["image_admission_verified"])

    def test_incomplete_build_arguments_do_not_trigger_node_observation(self) -> None:
        self.args = replace(
            self.args, build_plan=self.write("build-plan.json", {"unit": "incomplete"})
        )
        self.reject("BUILD_INPUTS_REQUIRED_TOGETHER")
        self.observe.assert_not_called()

    def enable_build(self, *, tool: bool = False) -> dict[str, Any]:
        recipe_name = "research-owner/Dockerfile"
        recipe = b"FROM fixture AS runtime\nARG PUBLIC_OPTION\n"
        self.public("research-platform", recipe_name, recipe)
        recipe_hash = hashlib.sha256(recipe).hexdigest()
        self.context.manifests["research-platform"]["files"][recipe_name] = {
            "sha256": recipe_hash
        }
        row = next(
            r
            for r in self.context.inventory["instances"]
            if r["id"] == self.research_id
        )
        row.pop("image")
        row["build"] = {
            "recipe": recipe_name,
            "target": "runtime",
            "source_sha256": "sha256:" + recipe_hash,
        }
        value = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:local": str(self.binding)},
            "nodes": self.spec["nodes"],
            "builds": {
                self.research_id: {"context": "research-owner", "build_arguments": {}}
            },
        }
        if tool:
            value["tool_builds"] = {
                "migration-tool": {
                    "node": "node-a",
                    "role": "discovery-research-platform/migrate",
                    "context": "research-owner",
                    "recipe": recipe_name,
                    "target": "runtime",
                    "source_sha256": "sha256:" + recipe_hash,
                    "build_arguments": {},
                }
            }
        path = self.write("build-plan.json", value)
        plan = build.compile_plan(self.context, path)
        result = {
            "status": "PLATFORM_OWNER_IMAGES_BUILT",
            "plan_sha256": plan.sha256,
            "mode": "qualification",
            "builds": [
                {
                    "instance": self.research_id,
                    "node": "node-a",
                    "role": row["role"],
                    "operation": str(uuid.uuid4()),
                    "node_receipt_sha256": "3" * 64,
                    "owner_result": {"native_image_id": self.built_image},
                }
            ],
        }
        if tool:
            result["tool_builds"] = [
                {
                    "tool": "migration-tool",
                    "node": "node-a",
                    "role": "discovery-research-platform/migrate",
                    "operation": str(uuid.uuid4()),
                    "node_receipt_sha256": "4" * 64,
                    "owner_result": {"native_image_id": "sha256:" + "5" * 64},
                }
            ]
        result_path = self.write("build-result.json", result)
        state = self.root / "build-state"
        state.mkdir(mode=0o700)
        self.args = replace(
            self.args, build_plan=path, build_result=result_path, build_state=state
        )
        self.observe.side_effect = None
        self.observe.return_value = copy.deepcopy(result)
        return result

    def test_build_alias_uses_authoritative_handoff_before_and_after_final_inventory(
        self,
    ) -> None:
        self.enable_build()
        result = self.run_assembly()
        self.assertTrue(result["target_receipt_observation_requested"])
        self.assertEqual(self.observe.call_count, 2)
        self.assertTrue(
            all(
                call.kwargs == {"observe_only": True}
                for call in self.observe.call_args_list
            )
        )
        env = (self.args.output / ("instance-" + self.research_id + ".env")).read_text()
        self.assertIn("AELEV_FIXTURE_IMAGE=" + self.built_image, env)
        plan = json.loads((self.args.output / "workflow.json").read_bytes())
        task = next(r for r in plan["steps"] if r["id"] == "migrate")
        self.assertEqual(task["image"], self.built_image)
        self.assertIn(
            "--build-inventory",
            json.loads((self.args.output / "assembly-receipt.json").read_bytes())[
                "workflow_plan_command"
            ],
        )

    def test_forged_build_result_is_rejected_by_existing_target_reconciliation(
        self,
    ) -> None:
        self.enable_build()
        self.observe.return_value["builds"][0]["owner_result"]["native_image_id"] = (
            "sha256:" + "f" * 64
        )
        self.reject("PLATFORM_BUILD_RESULT_DIFFERS_FROM_TARGET_JOURNAL")

    def test_tool_image_requires_matching_authoritative_operation_metadata(
        self,
    ) -> None:
        self.enable_build(tool=True)
        task = self.spec["tasks"]["migrate"]
        task["image"] = {"tool": "migration-tool"}
        task["image_bindings"] = {"AELEV_FIXTURE_IMAGE": {"tool": "migration-tool"}}
        self.run_assembly()
        plan = json.loads((self.args.output / "workflow.json").read_bytes())
        self.assertEqual(
            next(s for s in plan["steps"] if s["id"] == "migrate")["image"],
            "sha256:" + "5" * 64,
        )

    def test_unknown_tool_reference_is_rejected_before_observation(self) -> None:
        self.enable_build(tool=True)
        self.spec["tasks"]["migrate"]["image"] = {"tool": "foreign-tool"}
        self.reject("IMAGE_ALIAS_UNKNOWN")
        self.observe.assert_not_called()

    def test_private_input_mismatch_is_rejected_before_receipt_observation(
        self,
    ) -> None:
        self.enable_build()
        item = self.spec["instances"][self.research_id]["private_files"][
            "secrets/evidence.txt"
        ]
        Path(item["source"]).write_text("changed before assembly")
        self.reject("INPUT_DIGEST_MISMATCH")
        self.observe.assert_not_called()

    def test_incomplete_barrier_is_rejected_before_receipt_observation(self) -> None:
        self.enable_build()
        self.spec["barriers"]["await.runtime"]["instances"].remove(self.research_id)
        self.reject("BARRIER_COVERAGE_INCOMPLETE")
        self.observe.assert_not_called()

    def test_source_candidate_build_does_not_create_deployment_admission(self) -> None:
        self.enable_build()
        self.spec["mode"] = "deployment"
        self.reject("DEPLOYMENT_BUILD_ADMISSION_REQUIRED")
        self.observe.assert_not_called()

    def test_source_and_original_inventory_are_not_mutated(self) -> None:
        self.enable_build()
        before = copy.deepcopy(build.context_snapshot(self.context))
        self.run_assembly()
        self.assertEqual(build.context_snapshot(self.context), before)
        self.assertIn(
            "build",
            next(
                r
                for r in self.context.inventory["instances"]
                if r["id"] == self.research_id
            ),
        )

    def test_missing_real_environment_variable_is_not_filled_from_example(self) -> None:
        row = self.spec["instances"][self.research_id]
        row["environment_file"] = self.owner_file(
            "incomplete.env",
            ("AELEV_FIXTURE_COMPOSE_PROJECT=" + row["project"] + "\n").encode(),
        )
        self.reject("REQUIRED_ENV_INPUT_MISSING")

    def test_environment_interpolation_and_plaintext_credentials_are_rejected(
        self,
    ) -> None:
        row = self.spec["instances"][self.research_id]
        original = copy.deepcopy(row["environment_file"])
        for suffix in [
            b"AELEV_UNRESOLVED=$PEER_HOST\n",
            b"OPENAI_API_KEY=synthetic-private-value\n",
        ]:
            with self.subTest(suffix=suffix.split(b"=", 1)[0]):
                body = Path(original["path"]).read_bytes() + suffix
                row["environment_file"] = self.owner_file("unsafe.env", body)
                self.reject("ENV_LITERAL_REQUIRED|PLAINTEXT_SECRET_ENV_REFUSED")

    def test_duplicate_environment_names_are_rejected(self) -> None:
        row = self.spec["instances"][self.research_id]
        body = (
            Path(row["environment_file"]["path"]).read_bytes()
            + b"AELEV_FIXTURE_ENDPOINT=https://other.example:18443\n"
        )
        row["environment_file"] = self.owner_file("duplicate.env", body)
        self.reject("ENV_LITERAL_REQUIRED")

    def test_input_outside_explicit_pack_root_is_rejected(self) -> None:
        outside = self.write(
            "canonical-like-private-input.txt", b"must not be delivered"
        )
        item = self.spec["instances"][self.research_id]["private_files"][
            "secrets/evidence.txt"
        ]
        item.update(source=str(outside), sha256=subject.preflight.sha(outside))
        self.reject("OWNER_INPUT_OUTSIDE_ROOT")
        self.assertEqual(outside.read_bytes(), b"must not be delivered")

    def test_symlink_and_hardlink_inputs_are_refused(self) -> None:
        row = self.spec["instances"][self.research_id]["private_files"][
            "secrets/evidence.txt"
        ]
        original = Path(row["source"])
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                path = self.inputs / ("linked-" + kind)
                if kind == "symlink":
                    path.symlink_to(original)
                else:
                    os.link(original, path)
                row["source"] = str(path)
                self.reject("LINK_REFUSED|REGULAR_SINGLE_LINK_REQUIRED")
                path.unlink()
        row["source"] = str(original)

    def test_fifo_is_refused_without_blocking(self) -> None:
        path = self.inputs / "fifo"
        os.mkfifo(path, 0o600)
        with self.assertRaisesRegex(
            subject.AssemblyError, "REGULAR_SINGLE_LINK_REQUIRED"
        ):
            subject.Inputs().read(path, private=False)

    def test_world_readable_private_file_is_rejected(self) -> None:
        item = self.spec["instances"][self.research_id]["private_files"][
            "secrets/evidence.txt"
        ]
        Path(item["source"]).chmod(0o644)
        self.reject("PRIVATE_PERMISSIONS_REQUIRED|PRIVATE_INPUT_REQUIRED")

    def test_sdk_private_file_count_and_size_bounds_are_retained(self) -> None:
        row = self.spec["instances"][self.research_id]
        original = copy.deepcopy(row["private_files"])
        item = original["secrets/evidence.txt"]
        row["private_files"] = {
            f"secrets/file-{i:03}": copy.deepcopy(item) for i in range(128)
        }
        self.reject("PRIVATE_FILES_INVALID")
        row["private_files"] = original
        large = self.owner_file("too-large.bin", b"x" * (subject.MIB + 1))
        row["private_files"]["secrets/evidence.txt"] = {
            "source": large["path"],
            "sha256": large["sha256"],
            "mode": 0o600,
        }
        self.reject("FILE_SIZE_INVALID")

    def test_traversal_and_ancestor_destination_collisions_are_rejected(self) -> None:
        row = self.spec["instances"][self.research_id]
        item = row["private_files"].pop("secrets/evidence.txt")
        row["private_files"]["secrets/../escape"] = item
        self.reject("PRIVATE_DESTINATION_INVALID")
        row["private_files"] = {
            "secrets/evidence": item,
            "secrets/evidence/child": item,
        }
        self.reject("PRIVATE_FILE_COLLISION")

    def test_failure_in_final_root_preflight_cleans_only_owned_output(self) -> None:
        def check(
            lock: Path, sources: Path, inventory: Path, cosign: Path
        ) -> workflow.Context:
            if inventory == self.args.output / "inventory.json":
                raise workflow.WorkflowError("PLATFORM_FORCED_FINAL_PREFLIGHT_FAILURE")
            return self.load_context(lock, sources, inventory, cosign)

        self.load.side_effect = check
        self.reject("PLATFORM_FORCED_FINAL_PREFLIGHT_FAILURE")
        self.assertTrue(self.inputs.is_dir())
        self.assertTrue(self.binding.is_file())

    def test_replaced_output_object_is_preserved_during_failure_cleanup(self) -> None:
        foreign = self.write("foreign-private.txt", b"do not delete")
        name = "instance-" + self.research_id + ".env"

        def fail(context: workflow.Context, path: Path) -> workflow.Plan:
            target = self.args.output / name
            target.unlink()
            target.symlink_to(foreign)
            raise workflow.WorkflowError("PLATFORM_FORCED_COMPILE_FAILURE")

        with mock.patch.object(workflow, "compile_plan", side_effect=fail):
            self.commit_inputs()
            with self.assertRaisesRegex(
                workflow.WorkflowError, "PLATFORM_FORCED_COMPILE_FAILURE"
            ):
                subject.assemble(self.args)
        self.assertEqual(foreign.read_bytes(), b"do not delete")
        self.assertTrue((self.args.output / name).is_symlink())
        self.assertFalse((self.args.output / "assembly-receipt.json").exists())

    def test_input_drift_after_final_preflight_prevents_completion_receipt(
        self,
    ) -> None:
        item = self.spec["instances"][self.research_id]["private_files"][
            "secrets/evidence.txt"
        ]

        def change(
            lock: Path, sources: Path, inventory: Path, cosign: Path
        ) -> workflow.Context:
            context = self.load_context(lock, sources, inventory, cosign)
            if inventory == self.args.output / "inventory.json":
                Path(item["source"]).write_bytes(b"concurrent changed input")
            return context

        self.load.side_effect = change
        self.reject("INPUT_DIGEST_MISMATCH|INPUT_CHANGED")

    def test_generated_output_drift_after_compile_prevents_completion(self) -> None:
        original = workflow.compile_plan

        def change(context: workflow.Context, path: Path) -> workflow.Plan:
            plan = original(context, path)
            env = self.args.output / ("instance-" + self.research_id + ".env")
            env.write_bytes(env.read_bytes() + b"AELEV_OTHER=drift\n")
            return plan

        with mock.patch.object(workflow, "compile_plan", side_effect=change):
            self.reject("OUTPUT_CHANGED")

    def test_generated_output_permission_drift_prevents_completion_and_is_retained(
        self,
    ) -> None:
        original = workflow.compile_plan
        target = self.args.output / ("instance-" + self.research_id + ".env")

        def change(context: workflow.Context, path: Path) -> workflow.Plan:
            plan = original(context, path)
            target.chmod(0o644)
            return plan

        self.commit_inputs()
        with mock.patch.object(
            workflow, "compile_plan", side_effect=change
        ), self.assertRaisesRegex(subject.AssemblyError, "OUTPUT_CHANGED"):
            subject.assemble(self.args)
        self.assertTrue(target.is_file())
        self.assertFalse((self.args.output / "assembly-receipt.json").exists())

    def test_exact_json_bytes_are_parsed_with_duplicate_key_refusal(self) -> None:
        duplicate = self.write(
            "duplicate-spec.json", b'{"schema_version":1,"schema_version":1}'
        )
        with self.assertRaisesRegex(subject.AssemblyError, "DUPLICATE_JSON_KEY"):
            subject.read_json(subject.Inputs(), duplicate)

    def test_cli_success_uses_complete_assembly_and_reports_no_runtime_readiness(
        self,
    ) -> None:
        self.commit_inputs()
        command = [
            "platform_assembly.py",
            "--lock",
            str(self.args.lock),
            "--sources",
            str(self.args.sources),
            "--inventory",
            str(self.args.inventory),
            "--cosign",
            str(self.args.cosign),
            "--assembly",
            str(self.args.assembly),
            "--output",
            str(self.args.output),
        ]
        output = io.StringIO()
        with mock.patch.object(subject.sys, "argv", command), mock.patch.object(
            subject.sys, "stdout", output
        ):
            self.assertEqual(subject.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "PLATFORM_ASSEMBLY_BUNDLE_PREPARED")
        self.assertFalse(result["ready_to_start"])
        self.assertTrue((self.args.output / "assembly-receipt.json").is_file())

    def test_nonbuild_alias_cannot_change_pinned_inventory_image(self) -> None:
        original = copy.deepcopy(self.context)
        bound = copy.deepcopy(self.context)
        row = next(
            r for r in bound.inventory["instances"] if r["id"] == self.research_id
        )
        row["image"] = self.built_image
        with self.assertRaisesRegex(subject.AssemblyError, "NONBUILD_IMAGE_CHANGED"):
            subject.image_alias(
                {"instance": self.research_id},
                target_node="node-a",
                target_role=row["role"],
                context=bound,
                original=original,
                task=False,
            )

    def test_cli_error_does_not_expose_supplied_private_values(self) -> None:
        secret = "synthetic-private-token-do-not-print"
        invalid = self.write("invalid-spec.json", {"secret": secret})
        command = [
            os.sys.executable,
            str(Path(subject.__file__)),
            "--lock",
            str(self.lock),
            "--sources",
            str(self.sources),
            "--inventory",
            str(self.inventory_path),
            "--cosign",
            str(self.cosign),
            "--assembly",
            str(invalid),
            "--output",
            str(self.args.output),
        ]
        result = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=10
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(
            json.loads(result.stdout)["code"], "PLATFORM_ASSEMBLY_SPEC_INVALID"
        )
        self.assertNotIn(secret, result.stdout + result.stderr)

    def second_node(self) -> str:
        node = copy.deepcopy(self.context.inventory["nodes"][0])
        node.update(id="node-b", address="192.0.2.11")
        node["identity"]["configuration_ref"] = "config:node-b"
        self.context.inventory["nodes"].append(node)
        self.context.inventory["mode"] = "distributed"
        self.spec["nodes"]["node-b"] = copy.deepcopy(self.spec["nodes"]["node-a"])
        self.spec["nodes"]["node-b"]["artifact_root"] = str(self.root / "artifacts-b")
        self.spec["nodes"]["node-b"]["journal_root"] = str(self.root / "journals-b")
        ref = self.owner_file(
            "bootstrap-b.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "registrations": [{"server_instance": "server"}],
                }
            ).encode(),
        )
        self.spec["bootstraps"]["config:node-b"] = {**ref, "needs": ["await.server"]}
        row = next(
            r
            for r in reversed(self.context.inventory["instances"])
            if r["role"].startswith("discovery-research-platform/")
        )
        row["node"] = "node-b"
        self.spec["instances"][row["id"]]["workspace"] = str(
            self.root / "artifacts-b" / row["id"]
        )
        return row["id"]

    def test_distributed_replica_keeps_separate_node_bootstrap_and_workspace(
        self,
    ) -> None:
        self.make_scope(replica=True)
        replica = self.second_node()
        result = self.run_assembly()
        self.assertEqual(result["bootstrap_steps"], 2)
        document = json.loads((self.args.output / "workflow.json").read_bytes())
        start = next(
            s for s in document["steps"] if s["id"] == subject.start_step_id(replica)
        )
        self.assertIn("bootstrap.node-b", start["needs"])
        self.assertNotIn("bootstrap.node-a", start["needs"])
        self.assertFalse(result["physical_distribution_verified"])

    def test_cross_node_alias_is_rejected_before_observation(self) -> None:
        self.make_scope(replica=True)
        remote = self.second_node()
        self.spec["tasks"]["migrate"]["image"] = {"instance": remote}
        self.reject("IMAGE_ALIAS_BINDING_MISMATCH")

    def test_tool_alias_role_platform_and_receipt_bindings_are_closed(self) -> None:
        target = next(
            r
            for r in self.context.inventory["instances"]
            if r["id"] == self.research_id
        )
        metadata = {
            "node": "node-a",
            "role": "discovery-research-platform/migrate",
            "source": "research-platform",
            "owner": "research-owner",
            "platform": "linux/arm64",
            "native_image_id": self.built_image,
            "node_receipt_sha256": "4" * 64,
        }
        for key, value in [
            ("node", "other"),
            ("role", target["role"]),
            ("source", "infrastructure"),
            ("owner", "foreign"),
            ("platform", "linux/amd64"),
            ("node_receipt_sha256", ""),
        ]:
            with self.subTest(field=key):
                broken = {**metadata, key: value}
                bound = replace(
                    copy.deepcopy(self.context),
                    build_preparation={"tool_images": {"tool": broken}},
                )
                with self.assertRaisesRegex(
                    subject.AssemblyError, "TOOL_ALIAS_BINDING_MISMATCH"
                ):
                    subject.image_alias(
                        {"tool": "tool"},
                        target_node="node-a",
                        target_role="discovery-research-platform/migrate",
                        context=bound,
                        original=self.context,
                        task=True,
                    )

    def test_opaque_provider_image_is_not_a_generic_task_tool(self) -> None:
        role_name = next(
            r["role"]
            for r in self.context.inventory["instances"]
            if r["id"] == self.research_id
        )
        for role in self.context.catalogs["research-platform"]["roles"]:
            if role_name.endswith("/" + role["id"]):
                role["opaque"] = True
        self.reject("OPAQUE_TASK_IMAGE_REFUSED")

    def test_native_spire_build_tool_references_are_preserved_for_existing_validator(
        self,
    ) -> None:
        row = self.spec["instances"]["server"]
        row["native_lifecycle"] = {
            "kind": "spire",
            "runtime_image": {"build_tool": "spire-runtime"},
            "installer_image": {"build_tool": "spire-installer"},
            "input_directory": row["workspace"] + "/secrets/native",
            "server": {"bind_address": "0.0.0.0", "public_port": 38081},
        }
        self.commit_inputs()
        # The assembler must not reinterpret these existing symbolic references.
        inputs = subject.Inputs()
        prepared = subject.prepare(self.args, inputs)
        rendered, _, _ = subject.rendered(prepared, self.args.output)
        template = json.loads(rendered["instance-server.json"])
        self.assertEqual(template["native_lifecycle"], row["native_lifecycle"])
        self.assertFalse(self.args.output.exists())

    def test_source_context_drift_at_final_preflight_is_rejected(self) -> None:
        def change(
            lock: Path, sources: Path, inventory: Path, cosign: Path
        ) -> workflow.Context:
            context = self.load_context(lock, sources, inventory, cosign)
            if inventory == self.args.output / "inventory.json":
                context.manifests["research-platform"]["files"][
                    "research-owner/compose.yml"
                ]["sha256"] = ("f" * 64)
            return context

        self.load.side_effect = change
        self.reject("SOURCE_BINDING_CHANGED")

    def test_generated_directory_race_preserves_foreign_objects(self) -> None:
        original = subject.Output.directory

        def occupied(output: subject.Output, path: Path) -> None:
            path.mkdir(mode=0o700)
            (path / "foreign").write_bytes(b"preserve")
            original(output, path)

        self.commit_inputs()
        with mock.patch.object(subject.Output, "directory", occupied):
            with self.assertRaises(FileExistsError):
                subject.assemble(self.args)
        self.assertEqual((self.args.output / "foreign").read_bytes(), b"preserve")

    def test_project_variable_must_match_explicit_instance_project(self) -> None:
        self.spec["instances"][self.research_id]["project"] = "different-project"
        self.reject("PROJECT_ENV_MISMATCH")

    def test_missing_bootstrap_node_coverage_is_rejected(self) -> None:
        self.spec["bootstraps"].clear()
        self.reject("BOOTSTRAP_COVERAGE_INCOMPLETE")

    def test_catalog_runtime_cannot_be_silently_omitted_from_inventory(self) -> None:
        self.role("research-platform", "missing-runtime", "research-owner", "runtime")
        self.reject("CATALOG_COVERAGE_INCOMPLETE")

    def test_long_valid_instance_ids_generate_bounded_stable_step_ids(self) -> None:
        name = "a" * 96
        self.assertLessEqual(len(subject.start_step_id(name)), 96)
        self.assertEqual(subject.start_step_id(name), subject.start_step_id(name))

    def test_all_final_bindings_are_explicit_input_values(self) -> None:
        row = self.spec["instances"][self.research_id]
        row["endpoints"] = [
            {"name": "operator", "protocol": "https", "url": "https://192.0.2.10:29443"}
        ]
        self.spec["connections"] = [
            {
                "from": self.research_id,
                "to": "server:identity",
                "purpose": "technical",
                "trust_sha256": "sha256:" + "6" * 64,
                "peer_identity": "spiffe://unit.test/node",
            }
        ]
        self.run_assembly()
        inventory = json.loads((self.args.output / "inventory.json").read_bytes())
        final = next(r for r in inventory["instances"] if r["id"] == self.research_id)
        self.assertEqual(final["endpoints"], row["endpoints"])
        self.assertEqual(inventory["connections"], self.spec["connections"])


if __name__ == "__main__":
    unittest.main()
