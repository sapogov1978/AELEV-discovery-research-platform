"""Real private-file/contract checks; SSH, owner and node I/O are explicit doubles."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path
import struct
import tempfile
from typing import Any
import unittest
from unittest import mock
import uuid

import platform_assembly as assembly
import platform_fencing as fencing
import platform_workflow as workflow


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def blob(number: int) -> bytes:
    return (
        struct.pack(">I", 11)
        + b"ssh-ed25519"
        + struct.pack(">I", 32)
        + bytes([number]) * 32
    )


def public(number: int) -> bytes:
    return b"ssh-ed25519 " + base64.b64encode(blob(number)) + b" fixture\n"


def private_header(number: int) -> bytes:
    # Parser fixture, not an authenticating SSH key; transport is never run.
    def field(value: bytes) -> bytes:
        return struct.pack(">I", len(value)) + value

    raw = (
        b"openssh-key-v1\0"
        + field(b"none")
        + field(b"none")
        + field(b"")
        + struct.pack(">I", 1)
        + field(blob(number))
        + field(b"unit private portion")
    )
    return (
        b"-----BEGIN "
        + b"OPENSSH PRIVATE KEY-----\n"
        + base64.b64encode(raw)
        + b"\n-----END "
        + b"OPENSSH PRIVATE KEY-----\n"
    )


class SDKDouble:
    """Deterministic transport/owner state model, with no external process calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.packages: dict[str, dict[str, bytes]] = {}
        self.files: dict[str, bytes] = {}
        self.receipts: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self.installed: set[str] = set()
        self.effects = 0
        self.unknown = False

    def __call__(
        self, plan: workflow.Plan, value: dict[str, Any], evidence: Path, **options: Any
    ) -> dict[str, Any]:
        self.calls.append(copy.deepcopy(value))
        action = value["action"]
        if action == "pack":
            files = {
                name: (Path(value["root"]) / name).read_bytes()
                for name in value["files"]
            }
            records = {name: {"sha256": sha(body)} for name, body in files.items()}
            manifest = {
                "schema_version": 1,
                "scope": value["scope"],
                "files": records,
                "archive_sha256": sha(workflow.preflight.canonical(records)),
            }
            self.packages[sha(workflow.preflight.canonical(manifest))] = files
            return {"manifest": manifest}
        if action in {"deliver", "deliver-source"}:
            checksum = sha(workflow.preflight.canonical(value["manifest"]))
            target = str(
                Path(value["target"]) / (value["scope"] + "-" + checksum) / "payload"
            )
            if action == "deliver":
                self.files.update(
                    {
                        str(Path(target) / name): body
                        for name, body in self.packages[checksum].items()
                    }
                )
            return {"status": "ARTIFACT_MATERIALIZED", "path": target}
        request = value["request"]
        operation = request["operation"]
        if operation in self.receipts:
            if request != self.requests[operation]:
                raise AssertionError("changed target operation request")
            return copy.deepcopy(self.receipts[operation])
        if action == "status":
            return {"status": "NOT_OBSERVED"}
        if request["procedure"] != fencing.PROCEDURE or request["environment"] != {}:
            raise AssertionError("not the fixed owner operation")
        definition = json.loads(self.files[request["arguments"][2]])
        checksum = sha(workflow.preflight.canonical(definition))
        owner_action = request["arguments"][0]
        if owner_action == "task":
            self.effects += 1
            self.installed.add(checksum)
            if self.unknown:
                result = {"status": "RESULT_UNKNOWN"}
            else:
                result = {
                    "status": "COMMAND_SUCCEEDED",
                    "owner_result": {
                        "status": "OWNER_TASK_COMPLETED",
                        "configuration_sha256": checksum,
                    },
                }
        else:
            result = {
                "status": "COMMAND_SUCCEEDED",
                "owner_result": {
                    "status": (
                        "OWNER_NATIVE_PLANNED"
                        if owner_action == "plan"
                        else (
                            "OWNER_TASK_COMPLETED"
                            if checksum in self.installed
                            else "OWNER_ROLE_ABSENT"
                        )
                    ),
                    "configuration_sha256": checksum,
                },
            }
        self.requests[operation] = copy.deepcopy(request)
        self.receipts[operation] = copy.deepcopy(result)
        return result


class FencingWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        self.image = "example.invalid/owned-fencer@sha256:" + "a" * 64
        self.source = self.root / "source"
        self.source.mkdir()
        descriptor = {
            "schema_version": 1,
            "id": fencing.PROCEDURE,
            "owner": "postgresql",
            "kind": "operation",
            "procedure": fencing.PROCEDURE,
            "entrypoint": "postgresql/fencing_node_install.py",
            "actions": ["plan", "task", "status"],
            "helper_image": self.image,
        }
        self.source_files = {}
        for name in [
            fencing.RECIPE,
            "postgresql/fencing_node_install.py",
            "postgresql/fencing-node.py",
            "tools/node_execution.py",
            "tools/node_artifact.py",
            "tools/owner_compose.py",
            "postgresql/compose.yml",
        ]:
            path = self.source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            body = (
                json.dumps(descriptor).encode()
                if name == fencing.RECIPE
                else b"# explicit unit source double\n"
            )
            path.write_bytes(body)
            self.source_files[name] = {"sha256": sha(body), "text": True}
        archive = self.write("source.zip", b"unit source archive, never executed")
        self.manifest = {
            "schema_version": 2,
            "repository": "unit/owned",
            "source_commit": "a" * 40,
            "archive_sha256": sha(archive.read_bytes()),
            "files": self.source_files,
        }
        roles = [
            {
                "id": fencing.PROCEDURE,
                "owner": "postgresql",
                "kind": "operation",
                "recipes": [fencing.RECIPE],
            }
        ]
        instances = []
        configs = {}
        steps = []
        self.templates = {}
        names = [
            "etcd-1",
            "etcd-2",
            "etcd-3",
            "postgresql-fencer",
            "postgresql-1",
            "postgresql-2",
            "postgresql-3",
        ]
        for name in names:
            roles.append(
                {
                    "id": name,
                    "owner": "postgresql",
                    "kind": "runtime",
                    "recipes": ["postgresql/compose.yml"],
                }
            )
            template = {
                "recipes": ["postgresql/compose.yml"],
                "project_directory": str(self.root / "artifacts" / name),
                "project": name,
                "env_file": str(self.root / "artifacts" / name / ".env"),
                "inputs": {str(self.root / "artifacts" / name / ".env"): "b" * 64},
                "configuration_sha256": None,
            }
            path = self.write(name + ".json", template)
            configs["config:" + name] = str(path)
            self.templates["config:" + name] = template
            instances.append(
                {
                    "id": name,
                    "node": "node-a",
                    "role": "platform-infrastructure/" + name,
                    "image": self.image,
                    "configuration_ref": "config:" + name,
                    "configuration_sha256": "sha256:" + sha(path.read_bytes()),
                }
            )
            needs = []
            if name == "postgresql-fencer":
                needs = ["etcd-ready", "install-1", "install-2", "install-3"]
            elif name.startswith("postgresql-"):
                needs = ["fencer-ready"]
            steps.append(
                {
                    "id": "start-" + name,
                    "action": "start",
                    "instance": name,
                    "needs": needs,
                }
            )
        self.native = []
        for number in range(1, 4):
            key = self.write(f"input/admin-{number}", private_header(number))
            host_wire = blob(number + 10)
            hosts = self.write(
                f"input/known-{number}",
                f"[node{number}.example]:4022{number} ssh-ed25519 ".encode()
                + base64.b64encode(host_wire)
                + b"\n",
            )
            binding = {
                "kind": "ssh",
                "host": f"node{number}.example",
                "user": "root",
                "port": 40220 + number,
                "identity_file": str(key),
                "known_hosts_file": str(hosts),
                "evidence_root": str(self.root / f"ssh-evidence-{number}"),
            }
            envelope = {
                "schema_version": 1,
                "purpose": "postgresql-node-installer",
                "binding": binding,
                "inputs": {
                    str(key): sha(key.read_bytes()),
                    str(hosts): sha(hosts.read_bytes()),
                },
            }
            config = {
                "schema": 1,
                "cluster": "owned",
                "node": f"postgresql-{number}",
                "daemon_id": "owned-daemon",
                "image": self.image,
                "state_volume": f"owned-{number}-state",
                "secrets_volume": f"owned-{number}-credentials",
                "etcd": [
                    {"host": f"etcd{i}.example", "port": 12379} for i in range(1, 4)
                ],
                "timeout_seconds": 20,
            }
            capability = {
                "schema_version": 1,
                "cluster": "owned",
                "node": config["node"],
                "daemon_id": config["daemon_id"],
                "platform": "linux/arm64",
                "installation_root": f"/owned/node{number}/installation",
                "ssh_user": "root",
                "authorized_keys_file": f"/owned/node{number}/ssh/authorized_keys",
                "authorized_keys_sha256": "b" * 64,
                "host_key_sha256": sha(host_wire),
            }
            native = {
                "kind": fencing.PROCEDURE,
                "sql_instance": f"postgresql-{number}",
                "fencer_instance": "postgresql-fencer",
                "etcd_instances": ["etcd-1", "etcd-2", "etcd-3"],
                "binding": self.pin(f"input/binding-{number}.json", envelope),
                "source_archive": {
                    "path": str(archive),
                    "sha256": sha(archive.read_bytes()),
                },
                "target": {
                    "source_root": f"/owned/node{number}/sources",
                    "artifact_root": f"/owned/node{number}/artifacts",
                    "journal_root": f"/owned/node{number}/journal",
                },
                "node_configuration_file": self.pin(
                    f"input/node-{number}.json", config
                ),
                "capability_file": self.pin(
                    f"input/capability-{number}.json", capability
                ),
                "credentials": {
                    name: self.pin(f"input/{number}-{name}", b"explicit TLS unit bytes")
                    for name in fencing.CREDENTIALS
                },
                "runtime_public_keys": [
                    self.pin(f"input/runtime-{number}.pub", public(30))
                ],
            }
            self.native.append(native)
            template = {
                "recipes": [fencing.RECIPE],
                "native_operation": native,
                "configuration_sha256": None,
            }
            path = self.write(f"install-{number}.json", template)
            reference = f"config:install-{number}"
            configs[reference] = str(path)
            self.templates[reference] = template
            steps.append(
                {
                    "id": f"install-{number}",
                    "action": "task",
                    "node": "node-a",
                    "role": fencing.ROLE,
                    "image": self.image,
                    "configuration_ref": reference,
                    "configuration_sha256": "sha256:" + sha(path.read_bytes()),
                    "needs": [],
                }
            )
        steps += [
            {
                "id": "etcd-ready",
                "action": "await",
                "instances": ["etcd-1", "etcd-2", "etcd-3"],
                "needs": ["start-etcd-1", "start-etcd-2", "start-etcd-3"],
            },
            {
                "id": "fencer-ready",
                "action": "await",
                "instances": ["postgresql-fencer"],
                "needs": ["start-postgresql-fencer"],
            },
            {
                "id": "sql-ready",
                "action": "await",
                "instances": ["postgresql-1", "postgresql-2", "postgresql-3"],
                "needs": [
                    "start-postgresql-1",
                    "start-postgresql-2",
                    "start-postgresql-3",
                ],
            },
        ]
        binding = self.write("binding.json", {"kind": "local"})
        self.context = workflow.Context(
            lock={"sources": [{"admission_status": "SOURCE_RELEASE_CANDIDATE"}]},
            inventory={
                "mode": "qualification",
                "nodes": [
                    {
                        "id": "node-a",
                        "platform": "linux/arm64",
                        "executor": {"kind": "local", "reference": "operator:local"},
                    }
                ],
                "instances": instances,
            },
            roots={"infrastructure": self.source},
            manifests={"infrastructure": self.manifest},
            catalogs={
                "infrastructure": {"product": "platform-infrastructure", "roles": roles}
            },
        )
        self.document = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:local": str(binding)},
            "nodes": {
                "node-a": {
                    "source_roots": {"infrastructure": str(self.source)},
                    "artifact_root": str(self.root / "artifacts"),
                    "journal_root": str(self.root / "journal"),
                    "environment": {},
                }
            },
            "configurations": configs,
            "steps": steps,
            "gates": {
                name: {
                    "kind": "docker-health",
                    "timeout_seconds": 30,
                    "interval_seconds": 1,
                }
                for name in names
            },
        }

    def write(self, name: str, value: Any) -> Path:
        path = self.root / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(
            value if isinstance(value, bytes) else json.dumps(value).encode()
        )
        path.chmod(0o600)
        return path

    def pin(self, name: str, value: Any) -> dict[str, str]:
        path = self.write(name, value)
        return {"path": str(path), "sha256": sha(path.read_bytes())}

    def plan(self) -> workflow.Plan:
        return workflow.compile_plan(
            self.context, self.write("workflow.json", self.document)
        )

    def update(self, number: int = 1) -> None:
        reference = f"config:install-{number}"
        path = self.write(f"install-{number}.json", self.templates[reference])
        next(s for s in self.document["steps"] if s["id"] == f"install-{number}")[
            "configuration_sha256"
        ] = "sha256:" + sha(path.read_bytes())

    def test_strict_variant_preserves_inventory_and_separate_target_bindings(
        self,
    ) -> None:
        plan = self.plan()
        self.assertEqual(len(plan.context.inventory["instances"]), 7)
        self.assertEqual(set(plan.bindings), {"operator:local"})
        order = [s["id"] for s in plan.steps]
        self.assertLess(
            order.index("install-3"), order.index("start-postgresql-fencer")
        )
        self.assertLess(order.index("fencer-ready"), order.index("start-postgresql-1"))

    def test_unknown_native_fields_and_compose_masquerade_are_refused(self) -> None:
        for scope in ("top", "native"):
            with self.subTest(scope=scope):
                template = self.templates["config:install-1"]
                selected = template if scope == "top" else template["native_operation"]
                selected["command"] = "untrusted"
                self.update()
                with self.assertRaisesRegex(ValueError, "FENCING_.*INVALID"):
                    self.plan()
                del selected["command"]
        self.templates["config:install-1"] = copy.deepcopy(
            self.templates["config:etcd-1"]
        )
        self.templates["config:install-1"]["recipes"] = [fencing.RECIPE]
        self.update()
        with self.assertRaisesRegex(ValueError, "FENCING_NATIVE_TASK_REQUIRED"):
            self.plan()

    def test_whole_dag_and_partial_coverage_refused_before_sdk(self) -> None:
        for identity, needs, code in [
            ("start-postgresql-fencer", ["etcd-ready"], "INSTALL_DEPENDENCY_REQUIRED"),
            (
                "start-postgresql-fencer",
                ["install-1", "install-2", "install-3"],
                "DCS_READINESS_REQUIRED",
            ),
            (
                "start-postgresql-1",
                ["start-postgresql-fencer"],
                "FENCER_READINESS_REQUIRED",
            ),
        ]:
            with self.subTest(code=code):
                step = next(s for s in self.document["steps"] if s["id"] == identity)
                before = step["needs"]
                step["needs"] = needs
                with mock.patch.object(workflow, "sdk") as sdk:
                    with self.assertRaisesRegex(ValueError, code):
                        self.plan()
                    sdk.assert_not_called()
                step["needs"] = before
        self.document["steps"] = [
            s for s in self.document["steps"] if s["id"] != "install-3"
        ]
        del self.document["configurations"]["config:install-3"]
        next(s for s in self.document["steps"] if s["id"] == "start-postgresql-fencer")[
            "needs"
        ].remove("install-3")
        with self.assertRaisesRegex(ValueError, "NODE_COVERAGE_INVALID"):
            self.plan()

    def test_changed_hash_mode_host_key_admin_runtime_and_image_are_refused(
        self,
    ) -> None:
        native = self.native[0]
        initial = copy.deepcopy(native)
        cases = [
            lambda: native["source_archive"].update(sha256="0" * 64),
            lambda: Path(native["credentials"]["etcd-client.key"]["path"]).chmod(0o640),
            lambda: native.update(etcd_instances=["etcd-2", "etcd-1", "etcd-3"]),
            lambda: native.update(sql_instance="postgresql-2"),
        ]
        for mutate in cases:
            mutate()
            self.update()
            with self.assertRaises((ValueError, OSError)):
                self.plan()
            native.clear()
            native.update(copy.deepcopy(initial))
            Path(native["credentials"]["etcd-client.key"]["path"]).chmod(0o600)
        native["runtime_public_keys"] = [self.pin("input/reused-admin.pub", public(1))]
        self.update()
        with self.assertRaisesRegex(ValueError, "IDENTITIES_NOT_SEPARATE"):
            self.plan()

    def test_assembly_emits_native_template_without_dummy_env_or_preparation(
        self,
    ) -> None:
        native = self.native[0]
        row = {
            "node": "node-a",
            "role": fencing.ROLE,
            "image": self.image,
            "recipes": [fencing.RECIPE],
            "native_operation": native,
            "needs": [],
        }
        inputs = assembly.Inputs()
        config = assembly.configuration(
            "install-1",
            row,
            node="node-a",
            role_name=fencing.ROLE,
            task=True,
            context=self.context,
            original=self.context,
            inputs=inputs,
            input_root=self.root / "input",
            output=self.root / "out",
            nodes=self.document["nodes"],
        )
        prepared = assembly.Prepared(
            self.context,
            self.context,
            {
                "mode": "qualification",
                "deployment_id": self.document["deployment_id"],
                "nodes": self.document["nodes"],
                "instances": {},
            },
            (config,),
            {"instances": []},
            ({"id": "install-1", "action": "task"},),
            {},
            {},
            None,
        )
        files, _, document = assembly.rendered(prepared, self.root / "out")
        self.assertEqual(
            set(files), {"inventory.json", "workflow.json", "task-install-1.json"}
        )
        self.assertEqual(document["preparations"], {})
        self.assertEqual(
            set(json.loads(files["task-install-1.json"])), fencing.TEMPLATE_FIELDS
        )
        inputs.unchanged()

    def test_public_key_header_parser_refuses_truncation_and_encryption(self) -> None:
        self.assertEqual(fencing.admin_public(private_header(4)), blob(4))
        for value in (
            b"private",
            private_header(4).replace(b"b3Bl", b"!!!!"),
            private_header(4)[:-30],
        ):
            with self.assertRaises(ValueError):
                fencing.admin_public(value)

    def test_real_call_envelope_replay_and_fresh_status_preserve_original_task(
        self,
    ) -> None:
        plan = self.plan()
        step = next(s for s in plan.steps if s["id"] == "install-1")
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        sdk = SDKDouble()
        with mock.patch.object(workflow, "sdk", side_effect=sdk):
            configuration = workflow.plan_owner_step(plan, step, evidence)
            first = workflow.owner_call(plan, step, "task", configuration, evidence)
            operation = str(
                uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), "install-1/task")
            )
            original = copy.deepcopy(sdk.requests[operation])
            receipt = copy.deepcopy(sdk.receipts[operation])
            self.assertEqual(
                workflow.owner_call(plan, step, "task", configuration, evidence), first
            )
            self.assertEqual(
                workflow.owner_call(plan, step, "status", configuration, evidence),
                first,
            )
        self.assertEqual(sdk.effects, 1)
        self.assertEqual(sdk.requests[operation], original)
        self.assertEqual(sdk.receipts[operation], receipt)
        self.assertEqual(original["timeout_seconds"], 900)
        self.assertEqual(original["procedure"], fencing.PROCEDURE)
        self.assertEqual(original["arguments"][0], "task")
        self.assertTrue(
            all(c["binding"]["kind"] == "ssh" for c in sdk.calls if "binding" in c)
        )
        self.assertTrue(any(c["action"] == "deliver-source" for c in sdk.calls))

    def test_status_without_task_receipt_does_not_initialize(self) -> None:
        plan = self.plan()
        step = next(s for s in plan.steps if s["id"] == "install-1")
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        sdk = SDKDouble()
        with mock.patch.object(workflow, "sdk", side_effect=sdk):
            result = workflow.owner_call(plan, step, "status", None, evidence)
        self.assertEqual(result["status"], "OWNER_ROLE_ABSENT")
        self.assertEqual(sdk.effects, 0)
        self.assertFalse(any(c["action"] == "execute" for c in sdk.calls))

    def test_cached_task_receipt_does_not_hide_current_installation_loss(self) -> None:
        plan = self.plan()
        step = next(s for s in plan.steps if s["id"] == "install-1")
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        sdk = SDKDouble()
        with mock.patch.object(workflow, "sdk", side_effect=sdk):
            configuration = workflow.plan_owner_step(plan, step, evidence)
            workflow.owner_call(plan, step, "task", configuration, evidence)
            sdk.installed.clear()
            with self.assertRaisesRegex(ValueError, "CURRENT_INSTALLATION_UNCONFIRMED"):
                workflow.owner_call(plan, step, "status", configuration, evidence)
        self.assertEqual(sdk.effects, 1)

    def test_full_run_observes_new_tasks_and_blocks_descendants_on_unknown(
        self,
    ) -> None:
        plan = self.plan()
        sdk = SDKDouble()
        original = workflow.owner_call
        started: list[str] = []

        def owner(
            plan: workflow.Plan,
            step: dict[str, Any],
            action: str,
            configuration: str | None,
            evidence: Path,
            **options: Any,
        ) -> dict[str, Any]:
            if step["role"] == fencing.ROLE:
                return original(plan, step, action, configuration, evidence, **options)
            if action == "start":
                started.append(step["role"])
            return {
                "status": (
                    "OWNER_COMPOSE_PLANNED"
                    if action == "plan"
                    else "OWNER_ROLE_RUNNING"
                ),
                "configuration_sha256": "c" * 64,
                "health": "healthy",
            }

        with mock.patch.object(workflow, "sdk", side_effect=sdk), mock.patch.object(
            workflow, "owner_call", side_effect=owner
        ):
            workflow.run_plan(plan, self.root / "state")
            self.assertEqual(sdk.effects, 3)
            observed = workflow.run_plan(plan, self.root / "state", observe_only=True)
            self.assertEqual(
                len([s for s in observed["steps"] if s["action"] == "task"]), 3
            )
            workflow.run_plan(plan, self.root / "state")
            self.assertEqual(sdk.effects, 3)
        sdk = SDKDouble()
        sdk.unknown = True
        started.clear()
        with mock.patch.object(workflow, "sdk", side_effect=sdk), mock.patch.object(
            workflow, "owner_call", side_effect=owner
        ):
            with self.assertRaisesRegex(ValueError, "TASK_RECONCILIATION_REQUIRED"):
                workflow.run_plan(plan, self.root / "unknown-state")
        self.assertFalse(
            any(
                name.startswith("platform-infrastructure/postgresql-")
                for name in started
            )
        )

    def test_late_private_input_drift_is_refused_before_first_sdk_or_runtime(
        self,
    ) -> None:
        plan = self.plan()
        Path(self.native[2]["credentials"]["etcd-client.key"]["path"]).write_bytes(
            b"drift"
        )
        with mock.patch.object(workflow, "sdk") as sdk, mock.patch.object(
            workflow, "owner_call"
        ) as owner:
            with self.assertRaisesRegex(ValueError, "INPUT_CHANGED"):
                workflow.run_plan(plan, self.root / "state")
            sdk.assert_not_called()
            owner.assert_not_called()
        self.assertFalse((self.root / "state").exists())

    def test_nested_closed_schemas_refuse_before_delivery(self) -> None:
        for field in ("node_configuration_file", "capability_file", "binding"):
            with self.subTest(field=field):
                row = self.native[0][field]
                path = Path(row["path"])
                before = path.read_bytes()
                value = json.loads(before)
                value["command"] = "forbidden"
                path.write_text(json.dumps(value))
                row["sha256"] = sha(path.read_bytes())
                self.update()
                with mock.patch.object(workflow, "sdk") as sdk:
                    with self.assertRaisesRegex(ValueError, "FENCING_.*INVALID"):
                        self.plan()
                    sdk.assert_not_called()
                path.write_bytes(before)
                row["sha256"] = sha(before)

    def test_cross_purpose_volume_collision_refused_before_effects(self) -> None:
        reference = self.native[1]["node_configuration_file"]
        path = Path(reference["path"])
        value = json.loads(path.read_bytes())
        value["secrets_volume"] = "owned-1-state"
        path.write_text(json.dumps(value))
        reference["sha256"] = sha(path.read_bytes())
        self.update(2)
        with self.assertRaisesRegex(ValueError, "VOLUME_REUSED"):
            self.plan()

    def test_unused_native_template_and_invalid_action_are_refused(self) -> None:
        self.document["configurations"]["config:unused"] = self.document[
            "configurations"
        ]["config:install-1"]
        with self.assertRaisesRegex(ValueError, "TEMPLATE_USAGE_INVALID"):
            self.plan()
        del self.document["configurations"]["config:unused"]
        plan = self.plan()
        step = next(s for s in plan.steps if s["id"] == "install-1")
        with mock.patch.object(workflow, "sdk") as sdk:
            with self.assertRaisesRegex(ValueError, "ACTION_INVALID"):
                workflow.owner_call(plan, step, "start", None, self.root)
            sdk.assert_not_called()

    def test_trusted_host_key_mismatch_and_duplicate_json_refused(self) -> None:
        native = self.native[0]
        capability = native["capability_file"]
        path = Path(capability["path"])
        before = path.read_bytes()
        value = json.loads(before)
        value["host_key_sha256"] = "0" * 64
        path.write_text(json.dumps(value))
        capability["sha256"] = sha(path.read_bytes())
        self.update()
        with self.assertRaisesRegex(ValueError, "HOST_KEY_CHANGED"):
            self.plan()
        path.write_bytes(before[:-1] + b',"schema_version":1}')
        capability["sha256"] = sha(path.read_bytes())
        self.update()
        with self.assertRaisesRegex(ValueError, "DUPLICATE_JSON_KEY"):
            self.plan()

    def test_path_control_characters_are_refused(self) -> None:
        for value in ("/owned/a\nb", "/owned/a\rb", "/owned/a\x7fb"):
            with self.subTest(value=repr(value)):
                with self.assertRaisesRegex(ValueError, "PATH_INVALID"):
                    fencing.absolute(value)


if __name__ == "__main__":
    unittest.main()
