from __future__ import annotations

import unittest
from unittest import mock

from tools import local_quickstart


class LocalQuickstartTest(unittest.TestCase):
    def test_runtime_excludes_models_and_translation_roles(self) -> None:
        runtime = set(local_quickstart.INFRASTRUCTURE_RUNTIME)
        runtime.update(local_quickstart.RESEARCH_RUNTIME)
        runtime.update(local_quickstart.DISCOVERY_RUNTIME)
        self.assertTrue(runtime.isdisjoint(local_quickstart.FORBIDDEN_SERVICES))

    def test_build_excludes_models_and_translation_roles(self) -> None:
        build = {service for services in local_quickstart.BUILD_SERVICES.values() for service in services}
        self.assertTrue(build.isdisjoint(local_quickstart.FORBIDDEN_SERVICES))

    def test_every_product_ui_is_started(self) -> None:
        runtime = set(local_quickstart.INFRASTRUCTURE_RUNTIME)
        runtime.update(local_quickstart.RESEARCH_RUNTIME)
        runtime.update(local_quickstart.DISCOVERY_RUNTIME)
        self.assertTrue(
            {
                "platform-ui",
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
        with mock.patch.object(local_quickstart, "read_env", return_value=environment), mock.patch.object(
            local_quickstart.Path, "is_file", return_value=True
        ):
            self.assertFalse(local_quickstart.has_installed_advance_runtime())


if __name__ == "__main__":
    unittest.main()
