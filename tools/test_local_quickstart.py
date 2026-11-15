from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tools import local_quickstart


class LocalQuickstartTest(unittest.TestCase):
    def test_group_launch_retains_configured_native_compute_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            group = Path(temporary)
            owner = group / "deep-screening"
            owner.mkdir()
            (group / ".env").write_text("AELEV_DISCOVERY_ENGINE_COMPOSE_PROJECT=test\n")
            (owner / ".env").write_text(
                "AELEV_DSS_MODEL_CLIENT_SVID_VOLUME=owner-control-svid\n"
                "AELEV_DSS_MODEL_CLIENT_IDENTITY_FILE=/operator/identity.json\n"
            )
            with (
                mock.patch.object(local_quickstart, "DISCOVERY", group),
                mock.patch.object(local_quickstart, "run") as run,
            ):
                local_quickstart.compose(group, "up", "-d", "deep-screening-api")
            arguments = run.call_args.args[0]
            self.assertIn(str(owner / "deployment/compose.compute-client.spire.yml"), arguments)
            self.assertIn(str(owner / ".env"), arguments)
            self.assertLess(arguments.index("--file"), arguments.index("up"))
            self.assertNotIn("owner-control-svid", arguments)

    def test_partial_native_configuration_cannot_silently_drop_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            group = Path(temporary)
            owner = group / "deep-screening"
            owner.mkdir()
            (owner / ".env").write_text(
                "AELEV_DSS_MODEL_CLIENT_SVID_VOLUME=owner-control-svid\n"
            )
            with (
                mock.patch.object(local_quickstart, "DISCOVERY", group),
                mock.patch.object(local_quickstart, "run") as run,
                self.assertRaisesRegex(local_quickstart.QuickstartError, "incomplete native"),
            ):
                local_quickstart.compose(group, "up", "-d", "deep-screening-api")
            run.assert_not_called()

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


if __name__ == "__main__":
    unittest.main()
