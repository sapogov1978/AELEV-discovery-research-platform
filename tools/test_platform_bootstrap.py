"""Historical four-file vectors plus common workflow freshness and replay."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

import platform_bootstrap as subject
import platform_bootstrap_source as source
import platform_workflow as workflow
import test_platform_workflow as workflow_fixtures


def fixture() -> tuple[dict, dict]:
    request = {
        "owner": "infrastructure-spire",
        "schema_version": 1,
        "environment": "test",
        "resource_owner": "qualification-owner",
        "trust_domain": "technical.test",
        "spiffe_id": "spiffe://technical.test/qualification-owner/worker",
        "operation_id": str(uuid.uuid4()),
        "node_id": str(uuid.uuid4()),
        "server_address": "identity.technical.test",
        "server_port": 8081,
        "svid_ttl_seconds": 600,
        "actor": "qualification",
        "policy_mountpoints": ["identity.json", "network.json"],
    }
    projection = {
        key: request[key]
        for key in (
            "owner",
            "schema_version",
            "environment",
            "trust_domain",
            "spiffe_id",
            "node_id",
            "server_address",
            "server_port",
            "svid_ttl_seconds",
            "policy_mountpoints",
        )
    }
    files = {
        "plan.json": json.dumps(projection).encode(),
        "bundle.crt": b"fixture only",
        "join-token": str(uuid.uuid4()).encode(),
    }
    receipt = {
        "owner": "infrastructure-spire",
        "schema_version": 1,
        "kind": "agent-bootstrap-export",
        "resource_owner": request["resource_owner"],
        "operation_id": request["operation_id"],
        "node_id": request["node_id"],
        "request_digest": hashlib.sha256(
            json.dumps(request, sort_keys=True).encode()
        ).hexdigest(),
        "expires_at": time.time() + 600,
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()},
    }
    files["receipt.json"] = json.dumps(receipt).encode()
    return request, {
        name: base64.b64encode(raw).decode() for name, raw in files.items()
    }


class PackageTest(unittest.TestCase):
    def test_historical_four_file_package_and_current_mountpoints(self) -> None:
        request, encoded = fixture()
        files = subject.decode(encoded, request)
        self.assertEqual(set(files), subject.NAMES)
        self.assertEqual(
            json.loads(files["plan.json"])["policy_mountpoints"],
            request["policy_mountpoints"],
        )

    def test_foreign_extra_missing_corrupt_hash_and_invalid_expiry(self) -> None:
        request, valid = fixture()
        for failure in ("extra", "missing", "trust", "node", "hash", "expiry", "plan"):
            with self.subTest(failure=failure):
                encoded = dict(valid)
                receipt = json.loads(base64.b64decode(encoded["receipt.json"]))
                if failure == "extra":
                    encoded["ca.key"] = encoded["join-token"]
                elif failure == "missing":
                    del encoded["receipt.json"]
                elif failure == "trust":
                    encoded["bundle.crt"] = encoded["join-token"]
                elif failure == "plan":
                    encoded["plan.json"] = encoded["join-token"]
                else:
                    receipt[
                        {
                            "node": "node_id",
                            "hash": "request_digest",
                            "expiry": "expires_at",
                        }[failure]
                    ] = {"node": str(uuid.uuid4()), "hash": "f" * 64, "expiry": True}[
                        failure
                    ]
                    encoded["receipt.json"] = base64.b64encode(
                        json.dumps(receipt).encode()
                    ).decode()
                with self.assertRaisesRegex(
                    ValueError, "^PLATFORM_BOOTSTRAP_PACKAGE_INVALID$"
                ):
                    subject.decode(encoded, request)

    def test_reader_rejects_links_and_open_permissions(self) -> None:
        request, encoded = fixture()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name, raw in subject.decode(encoded, request).items():
                (root / name).write_bytes(raw)
                (root / name).chmod(0o600)
            self.assertEqual(subject.read(root), encoded)
            (root / "join-token").chmod(0o644)
            with self.assertRaisesRegex(ValueError, "FILE_INVALID"):
                subject.read(root)
            (root / "join-token").unlink()
            (root / "join-token").symlink_to(root / "bundle.crt")
            with self.assertRaisesRegex(ValueError, "FILE_INVALID"):
                subject.read(root)


class SourceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.request, self.encoded = fixture()
        receipt = json.loads(base64.b64decode(self.encoded["receipt.json"]))
        self.metadata = {
            key: receipt[key]
            for key in (
                "owner",
                "schema_version",
                "resource_owner",
                "operation_id",
                "node_id",
                "request_digest",
                "expires_at",
            )
        }
        self.metadata.update(
            phase="EXPORTED",
            export_volume="server_bootstrap-export-" + self.request["operation_id"],
            export_directory="package",
        )
        self.value = {
            "registration": self.request,
            "execution": {
                "procedure": "spire-install",
                "arguments": [
                    "export-bootstrap",
                    "server",
                    "sha256:" + "a" * 64,
                    "sha256:" + "b" * 64,
                ],
                "environment": {
                    "AELEV_INFRASTRUCTURE_SPIRE_INITIAL_INPUT": "/private/request"
                },
                "inputs": {
                    "/private/request/request.json": hashlib.sha256(
                        subject.preflight.canonical(self.request) + b"\n"
                    ).hexdigest()
                },
            },
        }
        self.volume = [
            {
                "Name": self.metadata["export_volume"],
                "Driver": "local",
                "Options": {},
                "Labels": {
                    "io.aelev.owner": "infrastructure-spire",
                    "io.aelev.installation": "server",
                    "io.aelev.role": "bootstrap-export-" + self.request["operation_id"],
                },
            }
        ]

    def test_real_reader_flags_and_fresh_export_after_copy(self) -> None:
        events = []

        def export(*args):
            events.append("export")
            return self.metadata

        def docker(arguments, environment):
            events.append(arguments[0])
            if arguments[0] == "volume":
                return json.dumps(self.volume).encode()
            self.assertEqual(arguments[arguments.index("--log-driver") + 1], "none")
            self.assertEqual(arguments[arguments.index("--user") + 1], "10001:10001")
            self.assertEqual(arguments[arguments.index("--network") + 1], "none")
            mount = arguments[arguments.index("--mount") + 1]
            self.assertIn(self.metadata["export_volume"], mount)
            self.assertNotIn("_operator", mount)
            self.assertTrue(mount.endswith(",readonly"))
            # Execute the generated old reader's syntax, without mounting or
            # touching any production state in this unit check.
            compile(arguments[-1], "bootstrap-reader", "exec")
            return json.dumps(self.encoded).encode()

        with mock.patch.object(source, "export", side_effect=export), mock.patch.object(
            source, "docker", side_effect=docker
        ):
            self.assertEqual(source.collect(self.value, None), self.encoded)
        self.assertEqual(events, ["export", "volume", "run", "export"])

    def test_revoke_after_copy_never_returns_package_even_on_retry(self) -> None:
        for _ in range(2):
            with mock.patch.object(
                source, "export", side_effect=[self.metadata, ValueError("revoked")]
            ) as export, mock.patch.object(
                source,
                "docker",
                side_effect=[
                    json.dumps(self.volume).encode(),
                    json.dumps(self.encoded).encode(),
                ],
            ):
                with self.assertRaisesRegex(ValueError, "revoked"):
                    source.collect(self.value, None)
                self.assertEqual(export.call_count, 2)

    def test_expiry_and_foreign_volume_refused_before_read(self) -> None:
        expired = {**self.metadata, "expires_at": time.time() - 1}
        with mock.patch.object(
            source, "export", return_value=expired
        ), mock.patch.object(source, "docker") as docker:
            with self.assertRaisesRegex(ValueError, "SOURCE_UNVERIFIED"):
                source.collect(self.value, None)
            docker.assert_not_called()
        self.volume[0]["Labels"]["io.aelev.installation"] = "foreign"
        with mock.patch.object(
            source, "export", return_value=self.metadata
        ), mock.patch.object(
            source, "docker", return_value=json.dumps(self.volume).encode()
        ) as docker:
            with self.assertRaisesRegex(ValueError, "SOURCE_UNVERIFIED"):
                source.collect(self.value, None)
            self.assertEqual(docker.call_count, 1)

    def test_each_export_uses_a_new_observation_id(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            operations = []

            def target(request, action):
                operations.append(request["operation"])
                directory = root / request["operation"]
                directory.mkdir()
                raw = b"{}"
                (directory / "stdout").write_bytes(raw)
                return {
                    "status": "COMMAND_SUCCEEDED",
                    "stdout_sha256": hashlib.sha256(raw).hexdigest(),
                }

            execution = SimpleNamespace(
                target=target, absolute=Path, private=lambda path: None
            )
            request = {
                **self.value["execution"],
                "operation": str(uuid.uuid4()),
                "state_root": str(root),
            }
            source.export(request, execution)
            source.export(request, execution)
            self.assertEqual(len(set(operations)), 2)
            self.assertNotIn(request["operation"], operations)


class WorkflowBootstrapTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = workflow_fixtures.PreparedWorkflowTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        for name in subject.HELPERS:
            target = f.context.roots["research-platform"] / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(
                Path(subject.__file__).with_name(Path(name).name).read_bytes()
            )
            f.context.manifests["research-platform"]["files"][name] = {
                "sha256": subject.preflight.sha(target)
            }
        self.request, self.encoded = fixture()
        f.context.catalogs["infrastructure"]["product"] = "platform-infrastructure"
        f.context.catalogs["infrastructure"]["roles"].append(
            {
                "id": "spire-server",
                "kind": "runtime",
                "owner": "spire",
                "recipes": ["compose.json"],
            }
        )
        server_template = {**f.template, "project": "server"}
        server_path = f.write("server-template.json", server_template)
        f.workflow["configurations"]["config:server"] = str(server_path)
        f.context.inventory["instances"].append(
            {
                "id": "server",
                "node": "node-a",
                "role": "platform-infrastructure/spire-server",
                "image": f.image,
                "configuration_ref": "config:server",
                "configuration_sha256": "sha256:" + subject.preflight.sha(server_path),
                "endpoints": [
                    {
                        "name": "server",
                        "protocol": "tls",
                        "url": "tls://identity.technical.test:8081",
                    }
                ],
            }
        )
        self.registration = {
            "server_instance": "server",
            "server_project": "server",
            "agent_project": "agent",
            "runtime_image": f.image,
            "installer_image": "sha256:" + "d" * 64,
            "request": self.request,
            "docker_socket_approval": "operator-root-equivalent-v1",
        }
        self.definition = {"schema_version": 1, "registrations": [self.registration]}
        self.pin()
        f.workflow["steps"].extend(
            [
                {
                    "id": "identity-server",
                    "action": "start",
                    "instance": "server",
                    "needs": [],
                },
                {
                    "id": "identity-node",
                    "action": "bootstrap",
                    "node": "node-a",
                    "needs": ["identity-server"],
                },
            ]
        )
        f.workflow["steps"][0]["needs"].append("identity-node")
        self.validation = mock.patch.object(
            subject.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        )
        self.validation.start()
        self.addCleanup(self.validation.stop)

    def pin(self) -> None:
        f = self.fixture
        path = f.write("bootstrap.json", self.definition)
        f.workflow["bootstraps"] = {"identity:node-a": str(path)}
        f.context.inventory["nodes"][0]["identity"] = {
            "configuration_ref": "identity:node-a",
            "configuration_sha256": "sha256:" + subject.preflight.sha(path),
            "server_endpoint": "server:server",
        }

    def test_common_plan_orders_server_bootstrap_then_owner(self) -> None:
        plan = self.fixture.plan()
        ids = [row["id"] for row in plan.steps]
        self.assertLess(ids.index("identity-server"), ids.index("identity-node"))
        self.assertLess(ids.index("identity-node"), ids.index("worker"))

    def test_apply_and_observation_dispatch_bootstrap_in_the_common_dag(self) -> None:
        plan = self.fixture.plan()
        events = []

        def owner(plan, step, action, configuration, evidence):
            events.append((step["id"], action))
            return {
                "status": (
                    "OWNER_TASK_COMPLETED" if action == "task" else "OWNER_ROLE_RUNNING"
                )
            }

        def bootstrap(plan, step, evidence, state, *, observe_only):
            events.append((step["id"], "observe" if observe_only else "bootstrap"))
            return {
                "id": step["id"],
                "action": "bootstrap",
                "node": step["node"],
                "registrations": [],
            }

        with mock.patch.object(
            workflow, "plan_owner_step", return_value="c" * 64
        ), mock.patch.object(
            workflow, "owner_call", side_effect=owner
        ), mock.patch.object(
            subject, "run", side_effect=bootstrap
        ):
            first = workflow.run_plan(plan, self.fixture.root / "state")
            self.assertLess(
                events.index(("identity-server", "start")),
                events.index(("identity-node", "bootstrap")),
            )
            self.assertLess(
                events.index(("identity-node", "bootstrap")),
                events.index(("worker", "start")),
            )
            events.clear()
            second = workflow.run_plan(
                plan, self.fixture.root / "state", observe_only=True
            )
            self.assertIn(("identity-node", "observe"), events)
            self.assertNotIn(("migration", "task"), events)
            for result in (first, second):
                self.assertFalse(result["full_platform_e2e_verified"])
                self.assertFalse(result["queue_resume_issued"])

    def test_whole_scope_refuses_address_scope_duplicate_and_missing_approval(
        self,
    ) -> None:
        for key, value in (
            ("server_project", "wrong"),
            ("docker_socket_approval", ""),
            ("runtime_image", "sha256:" + "c" * 64),
        ):
            with self.subTest(key=key):
                original = self.registration[key]
                self.registration[key] = value
                self.pin()
                self.fixture.assert_blocked("BOOTSTRAP_DEFINITION_INVALID")
                self.registration[key] = original
        self.request["server_address"] = "localhost"
        self.pin()
        self.fixture.assert_blocked("BOOTSTRAP_DEFINITION_INVALID")

    def test_missing_dependencies_and_coverage_fail_before_effects(self) -> None:
        self.fixture.workflow["steps"][-1]["needs"] = []
        self.fixture.assert_blocked("BOOTSTRAP_SERVER_DEPENDENCY_REQUIRED")
        self.fixture.workflow["steps"][-1]["needs"] = ["identity-server"]
        self.fixture.workflow["steps"][0]["needs"] = ["migration"]
        self.fixture.assert_blocked("BOOTSTRAP_RUNTIME_DEPENDENCY_REQUIRED")
        self.fixture.workflow["steps"].pop()
        self.fixture.assert_blocked("BOOTSTRAP_COVERAGE_INCOMPLETE")

    def test_definition_drift_blocks_before_any_owner_call(self) -> None:
        plan = self.fixture.plan()
        self.definition["registrations"][0]["request"]["actor"] = "changed"
        self.fixture.write("bootstrap.json", self.definition)
        with mock.patch.object(workflow, "owner_call") as owner:
            with self.assertRaisesRegex(workflow.WorkflowError, "PLAN_INPUT_CHANGED"):
                workflow.run_plan(plan, self.fixture.root / "state")
            owner.assert_not_called()

    def test_provider_validation_timeout_is_closed_without_raw_diagnostics(
        self,
    ) -> None:
        with mock.patch.object(
            subject.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("private command", 30),
        ):
            self.fixture.assert_blocked("BOOTSTRAP_DEFINITION_INVALID")

    def test_source_and_target_keep_distinct_ssh_bindings_and_roots(self) -> None:
        plan = self.fixture.plan()
        sdk_file = plan.context.roots["infrastructure"] / "tools/node_execution.py"
        sdk_file.parent.mkdir(parents=True, exist_ok=True)
        sdk_file.write_text(
            "# transport is mocked; no SSH connection in this unit test\n"
        )
        plan.context.manifests["infrastructure"]["files"]["tools/node_execution.py"] = {
            "sha256": subject.preflight.sha(sdk_file)
        }
        other = copy.deepcopy(plan.context.inventory["nodes"][0])
        other.update(
            id="node-b", executor={"kind": "ssh", "reference": "operator:node-b"}
        )
        plan.context.inventory["nodes"].append(other)
        plan.context.inventory["nodes"][0]["executor"] = {
            "kind": "ssh",
            "reference": "operator:node-a",
        }
        plan.bindings.update(
            {
                "operator:node-a": {"kind": "ssh", "host": "source.technical.test"},
                "operator:node-b": {"kind": "ssh", "host": "recipient.technical.test"},
            }
        )
        plan.workflow["nodes"]["node-b"] = {
            **copy.deepcopy(plan.workflow["nodes"]["node-a"]),
            "source_roots": {
                "infrastructure": "/recipient/infra",
                "research-platform": "/recipient/research",
            },
        }
        with mock.patch.object(
            subject.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, b'{"status":"SPIRE_AGENT_RUNNING"}', b""
            ),
        ) as child:
            for node, host in (
                ("node-a", "source.technical.test"),
                ("node-b", "recipient.technical.test"),
            ):
                subject.call(plan, node, {"action": "agent-status"}, self.fixture.root)
                value = json.loads(child.call_args.kwargs["input"])
                self.assertEqual(value["binding"]["host"], host)
                self.assertEqual(
                    value["envelope"]["sources"][0][0],
                    plan.workflow["nodes"][node]["source_roots"]["research-platform"],
                )
                self.assertEqual(child.call_args.args[0][1:4], ["-I", "-S", "-B"])

    def test_agent_project_conflict_is_rejected_before_effects(self) -> None:
        self.registration["agent_project"] = self.fixture.template["project"]
        self.pin()
        self.fixture.assert_blocked("BOOTSTRAP_DEFINITION_INVALID")

    def test_initial_and_completed_repeat_do_not_renew_or_copy_again(self) -> None:
        plan = self.fixture.plan()
        step = next(row for row in plan.steps if row["action"] == "bootstrap")
        state = self.fixture.root / "state"
        state.mkdir(mode=0o700)
        calls = []
        observed = {"status": "NOT_OBSERVED"}

        def sdk(plan, value, evidence):
            calls.append(value)
            if value["action"] == "status":
                return observed
            return {"status": "COMMAND_SUCCEEDED"}

        def deliver(plan, node, scope, root, files, evidence):
            return {
                "status": "ARTIFACT_MATERIALIZED",
                "path": str(
                    Path(plan.workflow["nodes"][node]["artifact_root"])
                    / scope
                    / "payload"
                ),
            }

        def call(plan, node, value, evidence):
            return (
                self.encoded
                if value["action"] == "collect"
                else {
                    "status": "SPIRE_AGENT_RUNNING",
                    "health": "healthy",
                    "container_id": "a" * 64,
                }
            )

        with mock.patch.object(workflow, "sdk", side_effect=sdk), mock.patch.object(
            workflow, "deliver_files", side_effect=deliver
        ) as delivery, mock.patch.object(
            subject, "call", side_effect=call
        ) as transport:
            first = subject.run(plan, step, state, state, observe_only=False)
            self.assertEqual(delivery.call_count, 2)
            observed["status"] = "COMMAND_SUCCEEDED"
            calls.clear()
            delivery.reset_mock()
            transport.reset_mock()
            with mock.patch.object(
                subject.time, "time", return_value=time.time() + 1000
            ):
                second = subject.run(plan, step, state, state, observe_only=False)
            self.assertEqual(first, second)
            self.assertEqual([row["action"] for row in calls], ["status"])
            delivery.assert_not_called()
            self.assertEqual(
                [row.args[2]["action"] for row in transport.call_args_list],
                ["agent-status"],
            )
            token = base64.b64decode(self.encoded["join-token"]).decode()
            self.assertNotIn(token, json.dumps(first) + json.dumps(calls))
            for failure in ("RESULT_UNKNOWN", "INTENT", "OWNER_COMMAND_FAILED"):
                observed["status"] = failure
                calls.clear()
                transport.reset_mock()
                with self.assertRaisesRegex(ValueError, "RECONCILE"):
                    subject.run(plan, step, state, state, observe_only=False)
                self.assertEqual([row["action"] for row in calls], ["status"])
                transport.assert_not_called()
            retained_path = next(state.glob("bootstrap-*.json"))
            retained = json.loads(retained_path.read_bytes())
            retained["execution"]["inputs"]["/foreign/input"] = "b" * 64
            workflow.save(retained_path, retained)
            calls.clear()
            with self.assertRaisesRegex(ValueError, "RETAINED_INPUT_SCOPE_CHANGED"):
                subject.run(plan, step, state, state, observe_only=False)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
