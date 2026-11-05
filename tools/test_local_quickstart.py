from __future__ import annotations

import unittest
from unittest import mock

from tools import local_quickstart


class LocalQuickstartTest(unittest.TestCase):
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
