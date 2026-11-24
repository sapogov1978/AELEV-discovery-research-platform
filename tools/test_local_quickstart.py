from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tools import local_quickstart


class LocalQuickstartTest(unittest.TestCase):
    def test_group_launch_retains_declared_owner_pki_configuration(self) -> None:
        with TemporaryDirectory() as temporary:
            group = Path(temporary)
            owner = group / "deep-screening"
            owner.mkdir()
            (group / ".env").write_text("AELEV_DISCOVERY_ENGINE_COMPOSE_PROJECT=test\n")
            (owner / ".env").write_text(
                "AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG=/run/secrets/model-client/declared.json\n"
            )
            with (
                mock.patch.object(local_quickstart, "DISCOVERY", group),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.compose(group, "up", "-d", "deep-screening-api")
            arguments = run.call_args.args[0]
            self.assertIn(str(owner / ".env"), arguments)
            self.assertLess(arguments.index("--file"), arguments.index("up"))
            self.assertNotIn("/run/secrets/model-client/declared.json", arguments)
            self.assertFalse(any("spire" in value.lower() for value in arguments))

    def test_unconfigured_owner_does_not_add_an_identity_overlay(self) -> None:
        with TemporaryDirectory() as temporary:
            group = Path(temporary)
            owner = group / "deep-screening"
            owner.mkdir()
            (owner / ".env").write_text(
                "AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG=\n"
            )
            with (
                mock.patch.object(local_quickstart, "DISCOVERY", group),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.compose(group, "up", "-d", "deep-screening-api")
            self.assertFalse(
                any("spire" in value.lower() for value in run.call_args.args[0])
            )

    def test_deep_database_is_an_infrastructure_capability(self) -> None:
        self.assertIn("deep_screening", local_quickstart.DATABASE_OWNERS)
        self.assertNotIn("deep-screening-database", local_quickstart.DISCOVERY_RUNTIME)
        self.assertLess(
            local_quickstart.DISCOVERY_PROVISION_TASKS.index(
                "deep-screening-database-identity-preparer"
            ),
            local_quickstart.DISCOVERY_PROVISION_TASKS.index("deep-screening-migrator"),
        )

    def test_deep_legacy_database_is_not_replaced_by_an_empty_store(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "password").write_text("preserved-legacy-credential")
            with (
                mock.patch.object(
                    local_quickstart, "database_identity_directory", return_value=root
                ),
                self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "legacy database"
                ),
            ):
                local_quickstart.issue_database_identity("deep_screening")
            self.assertEqual(
                (root / "password").read_text(), "preserved-legacy-credential"
            )
            self.assertEqual({p.name for p in root.iterdir()}, {"password"})

    def test_status_identity_trust_rejection_is_classified(self) -> None:
        with mock.patch.object(
            local_quickstart,
            "run",
            side_effect=subprocess.CalledProcessError(2, ["openssl", "verify"]),
        ):
            self.assertFalse(
                local_quickstart.status_identity_trusted(Path("publisher.crt"))
            )

    def test_untrusted_status_identity_is_rotated_without_secret_reset(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            owner = root / "owner"
            status = owner / "secrets/status"
            status.mkdir(parents=True)
            (status / "publisher.crt").write_text("old-certificate")
            (status / "publisher.key").write_text("old-key")
            (status / "client-secret").write_text("preserved-secret")
            platform = root / "platform-ui"
            for relative, value in (
                ("secrets/nginx/ca.crt", "shell-ca"),
                ("secrets/issuer/publisher.crt", "issuer"),
                ("secrets/issuer/publisher.key", "issuer-key"),
            ):
                path = platform / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
            keycloak = root / "keycloak"
            for relative, value in (
                ("secrets/https/ca.crt", "identity-ca"),
                ("secrets/admin-password", "admin-password"),
            ):
                path = keycloak / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)

            def prepare(arguments: list[str], **_: object) -> None:
                staged = Path(arguments[arguments.index("--root") + 1])
                staged.mkdir(parents=True)
                (staged / "publisher.crt").write_text("new-certificate")
                (staged / "publisher.key").write_text("new-key")

            with (
                mock.patch.object(local_quickstart, "PLATFORM", platform),
                mock.patch.object(local_quickstart, "KEYCLOAK", keycloak),
                mock.patch.object(
                    local_quickstart, "status_identity_trusted", return_value=False
                ),
                mock.patch.object(local_quickstart, "run", side_effect=prepare),
            ):
                local_quickstart.prepare_status_identity(owner)

            self.assertEqual((status / "publisher.crt").read_text(), "new-certificate")
            self.assertEqual((status / "publisher.key").read_text(), "new-key")
            self.assertEqual((status / "client-secret").read_text(), "preserved-secret")

    def test_runtime_excludes_models_and_translation_roles(self) -> None:
        runtime = set(local_quickstart.RESEARCH_RUNTIME)
        runtime.update(local_quickstart.DISCOVERY_RUNTIME)
        self.assertTrue(runtime.isdisjoint(local_quickstart.FORBIDDEN_SERVICES))

    def test_build_excludes_models_and_translation_roles(self) -> None:
        build = {
            service
            for services in local_quickstart.BUILD_SERVICES.values()
            for service in services
        }
        self.assertTrue(build.isdisjoint(local_quickstart.FORBIDDEN_SERVICES))

    def test_every_product_ui_is_started(self) -> None:
        runtime = set(local_quickstart.RESEARCH_RUNTIME)
        runtime.update(local_quickstart.DISCOVERY_RUNTIME)
        self.assertTrue(
            {
                "policy-management-ui",
                "discovery-scope-ui",
                "zone-ingestion-ui",
                "base-screening-ui",
                "advance-screening-ui",
                "deep-screening-ui",
            }.issubset(runtime)
        )

    def test_discovery_scope_outbox_is_part_of_normal_runtime(self) -> None:
        self.assertIn("discovery-scope-outbox", local_quickstart.RESEARCH_RUNTIME)

    def test_deep_screening_owner_identity_is_prepared_and_provisioned(self) -> None:
        self.assertIn(
            local_quickstart.DISCOVERY / "deep-screening",
            local_quickstart.OIDC_CA_OWNERS,
        )
        self.assertIn(
            "deep-screening-oidc-provision",
            local_quickstart.DISCOVERY_PROVISION_TASKS,
        )

    def test_discovery_scope_owner_identity_is_prepared_and_provisioned(self) -> None:
        self.assertIn(
            local_quickstart.RESEARCH / "discovery-scope",
            local_quickstart.OIDC_CA_OWNERS,
        )
        self.assertIn(
            "discovery-scope-oidc-provision",
            local_quickstart.BUILD_SERVICES[local_quickstart.RESEARCH],
        )

    def test_selected_public_env_keys_are_synchronized_without_secret_drift(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / ".env"
            example = root / ".env.example"
            target.write_text("PUBLIC=old\nSECRET=preserve-me\n", encoding="utf-8")
            target.chmod(0o600)
            example.write_text(
                "PUBLIC=new\nADDED=value\nSECRET=template-placeholder\n",
                encoding="utf-8",
            )

            local_quickstart.synchronize_env_keys(target, ("PUBLIC", "ADDED"))

            self.assertEqual(
                target.read_text(encoding="utf-8"),
                "PUBLIC=new\nSECRET=preserve-me\nADDED=value\n",
            )
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_source_recipe_is_not_treated_as_installed_runtime(self) -> None:
        environment = {"AELEV_ASC_DEPLOYMENT_COMPOSE_FILE": "./compose.source.yml"}
        with (
            mock.patch.object(local_quickstart, "read_env", return_value=environment),
            mock.patch.object(local_quickstart.Path, "is_file", return_value=True),
        ):
            self.assertFalse(local_quickstart.has_installed_advance_runtime())

    def test_product_shutdown_leaves_infrastructure_running(self) -> None:
        with mock.patch.object(local_quickstart, "compose") as compose:
            local_quickstart.down()
        self.assertEqual(
            [call.args[0] for call in compose.call_args_list],
            [local_quickstart.DISCOVERY, local_quickstart.RESEARCH],
        )

    def test_build_calls_provider_without_starting_it(self) -> None:
        with (
            mock.patch.object(local_quickstart, "infrastructure") as provider,
            mock.patch.object(local_quickstart, "compose") as compose,
        ):
            local_quickstart.build()
        provider.assert_called_once_with("build")
        self.assertTrue(all(call.args[1] == "build" for call in compose.call_args_list))


class FullRuntimeQuickstartTest(unittest.TestCase):
    def inputs(self, directory: Path) -> local_quickstart.FullRuntimeInputs:
        directory = directory.resolve()
        advance, deep = directory / "advance.env", directory / "deep.env"
        advance.write_text("OWNER_INPUT=advance\n")
        deep.write_text("OWNER_INPUT=deep\n")
        return local_quickstart.FullRuntimeInputs(
            advance_station_env=advance,
            deep_station_env=deep,
            allow_local_image_ids=True,
        )

    def test_full_plan_is_observational_and_default_stays_management_only(self) -> None:
        values = []
        with (
            mock.patch.object(
                local_quickstart.infrastructure_dependency,
                "load",
                return_value={"version": "fixture"},
            ),
            mock.patch.object(local_quickstart, "run") as run,
        ):
            for full in (False, True):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    local_quickstart.plan(full_runtime=full)
                values.append(json.loads(output.getvalue()))
        run.assert_not_called()
        self.assertNotIn("deep-screening-worker", values[0]["discovery"])
        self.assertIn("deep-screening-worker", values[1]["discovery"])
        self.assertIn("base-screening-triage-worker", values[1]["discovery"])
        self.assertFalse(values[1]["implicit_resume"])

    def test_full_infrastructure_uses_public_full_profile_once(self) -> None:
        with (
            mock.patch.object(
                local_quickstart.infrastructure_dependency,
                "ensure",
                return_value=Path("/fixture/infrastructure"),
            ),
            mock.patch.object(local_quickstart, "run") as run,
        ):
            local_quickstart.infrastructure("up", "--no-build", full_runtime=True)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            run.call_args.args[0][1:],
            [
                "/fixture/infrastructure/bootstrap.py",
                "up",
                "--full-runtime",
                "--no-build",
            ],
        )
        self.assertNotIn("--capability", run.call_args.args[0])

    def test_model_checks_are_owner_read_only_entrypoints(self) -> None:
        with mock.patch.object(local_quickstart, "full_compose") as compose:
            local_quickstart.check_paused_model_workers()
        self.assertEqual(len(compose.call_args_list), 3)
        for call in compose.call_args_list:
            self.assertEqual(
                call.args[1:7],
                ("run", "--rm", "--no-deps", "--entrypoint", "python", call.args[6]),
            )
            self.assertEqual(call.args[-1], "--check-only")
            self.assertNotIn("--job-id", call.args)
            self.assertNotIn("RESUME", call.args)

    def test_unsafe_reused_model_state_prevents_station_or_worker_start(self) -> None:
        with TemporaryDirectory() as temporary:
            inputs = self.inputs(Path(temporary))
            with (
                mock.patch.object(
                    local_quickstart,
                    "check_paused_model_workers",
                    side_effect=local_quickstart.QuickstartError("unsafe reused state"),
                ),
                mock.patch.object(local_quickstart, "full_compose") as compose,
                mock.patch.object(local_quickstart, "station_action") as station,
                mock.patch.object(
                    local_quickstart, "maintain_certificates"
                ) as certificates,
            ):
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "unsafe reused state"
                ):
                    local_quickstart.start_full_pipeline(inputs)
            compose.assert_not_called()
            station.assert_not_called()
            certificates.assert_not_called()

    def test_missing_declared_owner_task_fails_before_station_start(self) -> None:
        with TemporaryDirectory() as temporary:
            inputs = self.inputs(Path(temporary))
            with (
                mock.patch.object(local_quickstart, "check_paused_model_workers"),
                mock.patch.object(
                    local_quickstart,
                    "full_compose",
                    return_value=subprocess.CompletedProcess([], 0, "", ""),
                ),
                mock.patch.object(local_quickstart, "station_action") as station,
            ):
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "required provisioning roles"
                ):
                    local_quickstart.start_full_pipeline(inputs)
            station.assert_not_called()

    def test_full_start_does_not_resume_and_waits_for_certificate_check(self) -> None:
        with TemporaryDirectory() as temporary:
            inputs = self.inputs(Path(temporary))
            events = []

            def compose(
                directory: Path, *args: str, **_: object
            ) -> subprocess.CompletedProcess[str]:
                events.append(("compose", args))
                return subprocess.CompletedProcess(
                    [],
                    0,
                    "\n".join(local_quickstart.FULL_PROVISION_TASKS[directory]),
                    "",
                )

            with (
                mock.patch.object(
                    local_quickstart,
                    "check_paused_model_workers",
                    side_effect=lambda: events.append(("paused",)),
                ),
                mock.patch.object(
                    local_quickstart, "full_compose", side_effect=compose
                ),
                mock.patch.object(
                    local_quickstart,
                    "maintain_certificates",
                    side_effect=lambda *_args, **_kwargs: events.append(
                        ("certificates",)
                    ),
                ),
                mock.patch.object(
                    local_quickstart,
                    "station_action",
                    side_effect=lambda action, _inputs: events.append(
                        ("station", action)
                    ),
                ),
            ):
                local_quickstart.start_full_pipeline(inputs)
            self.assertEqual(events[0], ("paused",))
            self.assertLess(
                events.index(("certificates",)), events.index(("station", "start"))
            )
            self.assertFalse(any("RESUME" in str(event) for event in events))
            for event in events:
                if event[0] == "compose" and event[1][0] == "up":
                    self.assertIn("--no-deps", event[1])
                    self.assertGreater(len(event[1]), 5)

    def test_station_uses_only_normal_owner_cli_and_explicit_local_id_opt_in(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            inputs = self.inputs(Path(temporary))
            with mock.patch.object(local_quickstart, "run") as run:
                local_quickstart.station_action("prepare", inputs)
            self.assertEqual(run.call_count, 2)
            for call in run.call_args_list:
                arguments = call.args[0]
                self.assertIn("--allow-local-image-ids", arguments)
                self.assertIn("--env-file", arguments)
                self.assertTrue(arguments[1].endswith("/compute-runtime/station.py"))
                self.assertNotIn("--entrypoint", arguments)

    def test_full_build_does_not_issue_certificates_or_start_workers(self) -> None:
        with (
            mock.patch.object(local_quickstart, "infrastructure") as infrastructure,
            mock.patch.object(local_quickstart, "full_compose") as compose,
            mock.patch.object(
                local_quickstart, "maintain_certificates"
            ) as certificates,
            mock.patch.object(local_quickstart, "station_action") as station,
        ):
            local_quickstart.build(full_runtime=True)
        infrastructure.assert_called_once_with("build", full_runtime=True)
        self.assertTrue(all(call.args[1] == "build" for call in compose.call_args_list))
        certificates.assert_not_called()
        station.assert_not_called()

    def test_full_down_rejects_missing_owner_inputs_before_stopping_anything(
        self,
    ) -> None:
        with mock.patch.object(local_quickstart, "full_compose") as compose:
            with self.assertRaisesRegex(
                local_quickstart.QuickstartError, "explicit Advance and Deep"
            ):
                local_quickstart.down(full_runtime=True)
        compose.assert_not_called()

    def test_empty_certificate_directory_is_not_readiness(self) -> None:
        with mock.patch.object(local_quickstart, "run") as run:
            with self.assertRaisesRegex(
                local_quickstart.QuickstartError, "empty TLS directories"
            ):
                local_quickstart.maintain_certificates(
                    local_quickstart.FullRuntimeInputs(), install=True
                )
        run.assert_not_called()

    def test_owner_renewal_uses_existing_actions_without_forced_rotation(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            approval, binding = root / "approval.json", root / "binding.json"
            approval.write_text("{}")
            binding.write_text("{}")
            operator = root / "observability/delivery/renewal.py"
            operator.parent.mkdir(parents=True)
            operator.write_text("# existing owner operator fixture\n")
            inputs = local_quickstart.FullRuntimeInputs(
                certificate_maintenance=((root / "state", approval),),
                certificate_delivery=((root / "state", binding),),
            )
            with (
                mock.patch.object(
                    local_quickstart.infrastructure_dependency,
                    "ensure",
                    return_value=root,
                ),
                mock.patch.object(local_quickstart, "prepare_certificate_trust"),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.maintain_certificates(inputs, install=True)
            self.assertEqual(
                [call.args[0][2] for call in run.call_args_list],
                ["enroll", "bind-delivery", "once", "check", "install"],
            )
            self.assertFalse(
                any("--force" in call.args[0] for call in run.call_args_list)
            )

    def test_owner_error_cannot_leak_raw_stderr(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            approval = root / "approval.json"
            approval.write_text("{}")
            operator = root / "observability/delivery/renewal.py"
            operator.parent.mkdir(parents=True)
            operator.touch()
            inputs = local_quickstart.FullRuntimeInputs(
                certificate_maintenance=((root / "state", approval),)
            )
            error = subprocess.CalledProcessError(
                2,
                ["fixture"],
                output='{"code":"TELEMETRY_RENEWAL_BUSY"}',
                stderr="private fixture detail",
            )
            with (
                mock.patch.object(
                    local_quickstart.infrastructure_dependency,
                    "ensure",
                    return_value=root,
                ),
                mock.patch.object(local_quickstart, "run", side_effect=error),
            ):
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "TELEMETRY_RENEWAL_BUSY"
                ) as raised:
                    local_quickstart.maintain_certificates(inputs, install=True)
            self.assertNotIn("private fixture detail", str(raised.exception))

    def test_partial_initial_identity_is_rejected_without_any_producer_call(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output, issuer = root / "leaf", root / "issuer"
            output.with_suffix(".key").write_text("incomplete fixture")
            approval = root / "approval.json"
            approval.write_text(
                json.dumps(
                    {
                        "environment": "local",
                        "certificates": [
                            {
                                "certificate": str(output.with_suffix(".crt")),
                                "key": str(output.with_suffix(".key")),
                                "issuer_certificate": str(issuer.with_suffix(".crt")),
                                "issuer_key": str(issuer.with_suffix(".key")),
                            }
                        ],
                    }
                )
            )
            inputs = local_quickstart.FullRuntimeInputs(
                certificate_maintenance=((root / "state", approval),),
                initial_certificates=(
                    local_quickstart.InitialCertificate(
                        output,
                        issuer,
                        "clientAuth",
                        "URI:spiffe://fixture.local/client",
                    ),
                ),
                local_certificate_authorities=(issuer,),
            )
            with mock.patch.object(local_quickstart, "run") as run:
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "partial owner"
                ):
                    local_quickstart.prepare_initial_certificates(inputs)
            run.assert_not_called()

    def test_initial_creator_is_existing_hash_pinned_api_and_approval_bound(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output, issuer = root / "tls/client", root / "offline/issuer"
            approval = root / "approval.json"
            approval.write_text(
                json.dumps(
                    {
                        "environment": "test",
                        "certificates": [
                            {
                                "certificate": str(output.with_suffix(".crt")),
                                "key": str(output.with_suffix(".key")),
                                "issuer_certificate": str(issuer.with_suffix(".crt")),
                                "issuer_key": str(issuer.with_suffix(".key")),
                            }
                        ],
                    }
                )
            )
            wheel = (
                root
                / "observability/delivery/vendor"
                / local_quickstart.INITIAL_CERTIFICATE_WHEEL
            )
            wheel.parent.mkdir(parents=True)
            wheel.write_bytes(b"nonexecuted producer fixture")
            inputs = local_quickstart.FullRuntimeInputs(
                certificate_maintenance=((root / "state", approval),),
                initial_certificates=(
                    local_quickstart.InitialCertificate(
                        output,
                        issuer,
                        "serverAuth,clientAuth",
                        "URI:spiffe://fixture.local/client,DNS:localhost",
                    ),
                ),
                local_certificate_authorities=(issuer,),
            )
            with (
                mock.patch.object(
                    local_quickstart.infrastructure_dependency,
                    "ensure",
                    return_value=root,
                ),
                mock.patch.object(
                    local_quickstart,
                    "INITIAL_CERTIFICATE_WHEEL_SHA256",
                    hashlib.sha256(wheel.read_bytes()).hexdigest(),
                ),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.prepare_initial_certificates(inputs)
            self.assertEqual(run.call_count, 2)
            self.assertIn(
                "from aelev_observability_tools import authority,certificate",
                run.call_args.args[0][2],
            )
            self.assertEqual(
                run.call_args.args[0][-2:],
                [
                    "serverAuth,clientAuth",
                    "URI:spiffe://fixture.local/client,DNS:localhost",
                ],
            )
            self.assertFalse(output.with_suffix(".key").exists())

    def test_full_mode_missing_key_sync_preserves_owner_custom_endpoints(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / ".env"
            target.write_text("PUBLIC=https://owner.example:18443\nSECRET=preserve\n")
            target.with_name(".env.example").write_text(
                "PUBLIC=https://template.example\nNEW=declared\n"
            )
            local_quickstart.synchronize_env_keys(
                target, ("PUBLIC", "NEW"), only_missing=True
            )
            self.assertEqual(
                target.read_text(),
                "PUBLIC=https://owner.example:18443\nSECRET=preserve\nNEW=declared\n",
            )

    def test_native_acl_declarations_are_literal_add_only(self) -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary).resolve() / "owner-acls.json"
            command = [
                "--add",
                "--allow-principal",
                "User:CN=own-client",
                "--resource-pattern-type",
                "literal",
                "--operation",
                "Read",
                "--operation",
                "Describe",
                "--topic",
                "owned.example.v1",
            ]
            path.write_text(json.dumps([command, command]))
            inputs = local_quickstart.FullRuntimeInputs(
                kafka_acls=(path,),
                kafka_bootstrap="node.example:19092",
                kafka_operator_properties="operator.properties",
            )
            self.assertEqual(local_quickstart.native_acl_commands(inputs), [command])
            for changed in (
                ["--remove", *command[1:]],
                [value if value != "literal" else "prefixed" for value in command],
                [value if value != "owned.example.v1" else "*" for value in command],
                [value if value != "Read" else "Alter" for value in command],
            ):
                path.write_text(json.dumps([changed]))
                with self.assertRaises(local_quickstart.QuickstartError):
                    local_quickstart.native_acl_commands(inputs)

    def test_invalid_acl_blocks_full_up_before_any_bootstrap_effect(self) -> None:
        with TemporaryDirectory() as temporary:
            inputs = self.inputs(Path(temporary))
            with mock.patch.object(local_quickstart, "initialize") as initialize:
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "Kafka ACL declarations"
                ):
                    local_quickstart.up(full_runtime=True, full_inputs=inputs)
            initialize.assert_not_called()

    def test_native_acl_operation_uses_own_operator_recipe_and_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            recipe = root / "kafka/compose.operator.yml"
            recipe.parent.mkdir()
            recipe.touch()
            inputs = local_quickstart.FullRuntimeInputs(
                kafka_bootstrap="node.example:19092",
                kafka_operator_properties="owner.properties",
            )
            with (
                mock.patch.object(
                    local_quickstart.infrastructure_dependency,
                    "ensure",
                    return_value=root,
                ),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.apply_kafka_permissions(inputs, [["--add", "fixture"]])
            args = run.call_args.args[0]
            self.assertIn(str(recipe), args)
            self.assertIn("kafka-acl-provisioner", args)
            self.assertEqual(
                args[-6:],
                [
                    "--bootstrap-server",
                    "node.example:19092",
                    "--command-config",
                    "/run/secrets/kafka-operator/owner.properties",
                    "--add",
                    "fixture",
                ],
            )
            self.assertNotIn("--entrypoint", args)
            self.assertTrue(run.call_args.kwargs["capture"])

    def test_local_plaintext_cannot_be_substituted_for_full_tls_kafka(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            env = root / "kafka/.env"
            env.parent.mkdir()
            env.write_text("AELEV_INFRASTRUCTURE_KAFKA_PROFILE=local\n")
            with mock.patch.object(
                local_quickstart.infrastructure_dependency, "ensure", return_value=root
            ):
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "mTLS/ACL"
                ):
                    local_quickstart.require_network_kafka()
                env.write_text("AELEV_INFRASTRUCTURE_KAFKA_PROFILE=network\n")
                local_quickstart.require_network_kafka()

    def test_private_identity_delegates_exact_existing_binding_without_issuer_mount(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            inputs = self.inputs(root)
            station = inputs.advance_station_env
            assert station is not None
            station.write_text("AELEV_ASC_COMPUTE_TLS_VOLUME=fixture_provider_tls\n")
            for owner in ("advance-screening", "deep-screening"):
                directory = root / "discovery" / owner
                directory.mkdir(parents=True)
                (directory / ".env").write_text("DECLARED=1\n")
            key, policy, settings, trust = (
                root / "server.key",
                root / "identity.json",
                root / "settings.json",
                root / "client-ca.crt",
            )
            for file in (key, policy, settings, trust):
                file.write_text("metadata fixture, never executed\n")
                file.chmod(0o600)
            approval, binding = root / "approval.json", root / "binding.json"
            approval.write_text(
                json.dumps(
                    {
                        "consumer_owner": "fixture",
                        "certificates": [{"id": "declared-leaf", "key": str(key)}],
                    }
                )
            )
            binding.write_text(
                json.dumps(
                    {
                        "consumer_owner": "fixture",
                        "destinations": [
                            {"id": "declared-leaf", "volume": "fixture_provider_tls"}
                        ],
                    }
                )
            )
            operator = root / "infrastructure/prepare_identity_volume.py"
            operator.parent.mkdir()
            operator.touch()
            job = local_quickstart.IdentityVolume(
                "advance-screening",
                "fixture_provider_tls",
                10001,
                10001,
                key,
                policy,
                settings,
            )
            from dataclasses import replace

            inputs = replace(
                inputs,
                certificate_maintenance=((root / "state", approval),),
                certificate_delivery=((root / "state", binding),),
                identity_volumes=(job,),
                identity_volume_trust=((job.volume, trust),),
            )
            with (
                mock.patch.object(local_quickstart, "DISCOVERY", root / "discovery"),
                mock.patch.object(
                    local_quickstart.infrastructure_dependency,
                    "ensure",
                    return_value=operator.parent,
                ),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.preplace_private_identities(inputs)
                args = run.call_args.args[0]
                self.assertEqual(args[1], str(operator))
                self.assertEqual(args[args.index("--binding") + 1], str(binding))
                self.assertEqual(args[args.index("--key") + 1], str(key))
                self.assertEqual(args[-2:], ["--trust", str(trust)])
                self.assertFalse(any("issuer" in argument for argument in args))
                run.reset_mock()
                binding.write_text(
                    json.dumps(
                        {
                            "consumer_owner": "foreign",
                            "destinations": [
                                {"id": "declared-leaf", "volume": job.volume}
                            ],
                        }
                    )
                )
                with self.assertRaisesRegex(
                    local_quickstart.QuickstartError, "exact existing public delivery"
                ):
                    local_quickstart.preplace_private_identities(inputs)
                run.assert_not_called()

    def test_object_storage_provision_passes_complete_owned_policy_contract(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            minio = root / "minio"
            (minio / "secrets").mkdir(parents=True)
            (minio / "secrets/sites-ca.crt").write_text("fixture CA\n")
            discovery = root / "discovery"
            secrets = discovery / "zone-ingestion/secrets/object-storage"
            secrets.mkdir(parents=True)
            (secrets / "access-key").write_text("owned-fixture-access\n")
            (secrets / "secret-key").write_text("owned-fixture-secret\n")
            inputs = self.inputs(root)
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.dict(
                        local_quickstart.os.environ, {"DRP_QUICKSTART_SKIP_BUILD": "1"}
                    )
                )
                stack.enter_context(mock.patch.object(local_quickstart, "MINIO", minio))
                stack.enter_context(
                    mock.patch.object(local_quickstart, "DISCOVERY", discovery)
                )
                for function in (
                    "initialize",
                    "require_network_kafka",
                    "require_owner_kafka_tls",
                    "maintain_certificates",
                    "infrastructure",
                    "apply_kafka_permissions",
                    "native_acl_commands",
                    "wait_url",
                    "provision_database",
                    "run_task",
                    "start_full_pipeline",
                    "status",
                ):
                    stack.enter_context(mock.patch.object(local_quickstart, function))
                compose = stack.enter_context(
                    mock.patch.object(local_quickstart, "compose")
                )
                local_quickstart.up(full_runtime=True, full_inputs=inputs)
            calls = [
                call
                for call in compose.call_args_list
                if "bucket-provisioner" in call.args
            ]
            self.assertEqual(len(calls), 1)
            call = calls[0]
            environment = call.kwargs["environment"]
            required = {
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET",
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY",
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY",
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_POLICY",
            }
            exported = {
                call.args[index + 1]
                for index, value in enumerate(call.args)
                if value == "-e"
            }
            self.assertEqual(set(environment), required)
            self.assertEqual(exported, required)
            self.assertEqual(
                environment["AELEV_INFRASTRUCTURE_MINIO_PROVISION_POLICY"],
                "zone-ingestion-revisions",
            )
            self.assertNotIn("owned-fixture-access", call.args)
            self.assertNotIn("owned-fixture-secret", call.args)

    def test_cold_full_start_delivers_before_receivers_and_acls_before_topics(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            inputs = self.inputs(root)
            events = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.dict(
                        local_quickstart.os.environ, {"DRP_QUICKSTART_SKIP_BUILD": "1"}
                    )
                )
                stack.enter_context(
                    mock.patch.object(local_quickstart, "MINIO", root / "empty-minio")
                )
                for function in (
                    "initialize",
                    "require_network_kafka",
                    "require_owner_kafka_tls",
                    "maintain_certificates",
                    "infrastructure",
                    "apply_kafka_permissions",
                    "run_task",
                    "start_full_pipeline",
                ):
                    stack.enter_context(
                        mock.patch.object(
                            local_quickstart,
                            function,
                            side_effect=lambda *args,
                            name=function,
                            **_kwargs: events.append((name, args)),
                        )
                    )
                stack.enter_context(
                    mock.patch.object(
                        local_quickstart,
                        "native_acl_commands",
                        return_value=[["declared"]],
                    )
                )
                for function in ("wait_url", "provision_database", "compose", "status"):
                    stack.enter_context(mock.patch.object(local_quickstart, function))
                local_quickstart.up(full_runtime=True, full_inputs=inputs)
            names = [name for name, _ in events]
            self.assertLess(
                names.index("maintain_certificates"), names.index("infrastructure")
            )
            self.assertLess(
                names.index("apply_kafka_permissions"), names.index("run_task")
            )
            phases = [
                index for index, name in enumerate(names) if name == "infrastructure"
            ]
            self.assertEqual(len(phases), 2)
            self.assertLess(phases[0], names.index("apply_kafka_permissions"))
            self.assertLess(names.index("apply_kafka_permissions"), phases[1])
            self.assertLess(names.index("run_task"), names.index("start_full_pipeline"))
            self.assertTrue(
                any(
                    name == "run_task" and args[-1] == "advance-screening-migrator"
                    for name, args in events
                )
            )


if __name__ == "__main__":
    unittest.main()
