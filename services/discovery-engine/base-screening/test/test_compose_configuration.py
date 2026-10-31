"""Service-owned Compose checks for base-screening."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_PATH = SERVICE_ROOT / "compose.yml"
ONE_SHOT = {
    "migrator",
    "topic-provisioner",
    "status-provision",
    "oidc-provision",
    "telemetry-data-init",
    "dashboard-publisher",
}


OWNER = "base-screening"


def _logical_model(model: dict[str, Any]) -> dict[str, Any]:
    """Check canonical namespaces before asserting unchanged logical-role behavior."""
    prefix = OWNER + "-"
    preserved = {"base-screening-data", "base-screening-egress"}

    def logical(name: str) -> str:
        return name if name in preserved else name.removeprefix(prefix)

    for section in ("services", "networks", "volumes"):
        assert all(name.startswith(prefix) for name in model.get(section, {}))
        model[section] = {
            logical(name): value for name, value in model.get(section, {}).items()
        }
    for service in model["services"].values():
        for field in ("depends_on", "networks"):
            if field in service:
                service[field] = {
                    logical(name): value for name, value in service[field].items()
                }
        for volume in service.get("volumes", []):
            if volume["type"] == "volume":
                volume["source"] = logical(volume["source"])
    return model


def _resolved_compose(
    *,
    remote: bool = False,
    include_profiles: bool = True,
    profiles: tuple[str, ...] | None = None,
    triage_image: str | None = None,
    triage_concurrency: int = 1,
    restart_policies: dict[str, str] | None = None,
    egress_certificate_paths: dict[str, str] | None = None,
) -> dict[str, Any]:
    source = COMPOSE_PATH.read_text(encoding="utf-8")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
    }
    for variable in re.findall(r"\$\{([A-Z][A-Z0-9_]*):\?[^}]*\}", source):
        environment[variable] = "test"
    environment.update(
        {
            "AELEV_BSS_HTTP_PORT": "18182",
            "AELEV_BSS_UI_PUBLIC_PORT": "18084",
            "AELEV_BSS_SECRET_GID": "20",
            "AELEV_BSS_PRESENTATION_UI_PROVISION_UID": "501",
            "AELEV_BSS_PRESENTATION_UI_INTERVAL_SECONDS": "30",
            "AELEV_BSS_PRESENTATION_UI_TIMEOUT_SECONDS": "5",
            "AELEV_BSS_PRESENTATION_UI_DESCRIPTION_REVISION": "1",
            "AELEV_BSS_PRESENTATION_UI_MEMORY_LIMIT": "128m",
            "AELEV_BSS_TELEMETRY_MEMORY_LIMIT": "256m",
            "AELEV_BSS_TELEMETRY_SUBNET": "10.253.31.0/24",
            "AELEV_BSS_TELEMETRY_UPLINK_SUBNET": "10.253.32.0/24",
            "AELEV_BSS_GRAFANA_SECRET_GID": "20",
        }
    )
    environment["AELEV_BSS_EGRESS_GATEWAY_URL"] = (
        "https://gateway.invalid:18497"
        if remote
        else "https://public-egress-gateway:8080"
    )
    environment["AELEV_BSS_EGRESS_NETWORK_EXTERNAL"] = "false" if remote else "true"
    environment["AELEV_BSS_TRIAGE_CONCURRENCY"] = str(triage_concurrency)
    if triage_image is not None:
        environment["AELEV_BSS_TRIAGE_IMAGE"] = triage_image
    environment.update(restart_policies or {})
    environment.update(egress_certificate_paths or {})
    environment["AELEV_BSS_EGRESS_NETWORK"] = (
        "test-owned-egress-route" if remote else "test-provider-access"
    )
    command = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "-f",
        str(COMPOSE_PATH),
    ]
    if profiles is not None:
        for profile in profiles:
            command.extend(["--profile", profile])
    elif include_profiles:
        command.extend(["--profile", "*"])
    command.extend(
        [
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ]
    )
    result = subprocess.run(
        command,
        cwd=SERVICE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return _logical_model(json.loads(result.stdout))


@unittest.skipUnless(shutil.which("docker"), "Docker CLI is required")
class BaseScreeningComposeTest(unittest.TestCase):
    def test_renewal_certificate_paths_preserve_legacy_defaults(self) -> None:
        legacy = _resolved_compose()["services"]["triage-worker"]["environment"]
        self.assertEqual(
            legacy["AELEV_BSS_EGRESS_GATEWAY_CA_PATH"], "/run/secrets/egress/ca.pem"
        )
        self.assertEqual(
            legacy["AELEV_BSS_EGRESS_CLIENT_CERT_PATH"],
            "/run/secrets/egress/client.pem",
        )
        paths = {
            "AELEV_BSS_EGRESS_GATEWAY_CA_PATH": "/run/secrets/egress/ca.crt",
            "AELEV_BSS_EGRESS_CLIENT_CERT_PATH": "/run/secrets/egress/client.crt",
        }
        current = _resolved_compose(egress_certificate_paths=paths)["services"][
            "triage-worker"
        ]
        for name, value in paths.items():
            self.assertEqual(current["environment"][name], value)
        self.assertEqual(
            current["environment"]["AELEV_BSS_EGRESS_CLIENT_KEY_PATH"],
            "/run/secrets/egress/client.key",
        )

    def test_every_python_role_uses_only_the_local_progress_probe(self) -> None:
        services = _resolved_compose(triage_concurrency=4)["services"]
        for name, role in {
            "api": "api",
            "delivery-worker": "delivery-worker",
            "snapshot-recovery-worker": "snapshot-recovery-worker",
            "delta-consumer": "consumer",
            "outbox-publisher": "outbox-publisher",
            "triage-worker": "triage-worker",
            "policy-projection-consumer": "policy-projection-consumer",
        }.items():
            selected = services[name]
            self.assertEqual(
                selected["healthcheck"]["test"],
                [
                    "CMD",
                    "python",
                    "-S",
                    "/opt/aelev/src/base_screening/local_health.py",
                ],
            )
            self.assertEqual(selected["environment"]["AELEV_BSS_HEALTH_ROLE"], role)
        self.assertEqual(
            services["triage-worker"]["environment"]["AELEV_BSS_TRIAGE_CONCURRENCY"],
            "4",
        )
        self.assertEqual(services["api"]["healthcheck"]["interval"], "5s")
        self.assertEqual(services["api"]["healthcheck"]["retries"], 20)

    def test_triage_override_does_not_change_other_runtime_images(self) -> None:
        defaults = _resolved_compose()["services"]
        selected = _resolved_compose(
            triage_image="test/triage:verified", triage_concurrency=4
        )["services"]
        self.assertEqual(selected["triage-worker"]["image"], "test/triage:verified")
        self.assertEqual(
            selected["triage-worker"]["environment"]["AELEV_BSS_TRIAGE_CONCURRENCY"],
            "4",
        )
        for name in ("api", "migrator", "delta-consumer", "outbox-publisher"):
            self.assertEqual(selected[name]["image"], defaults[name]["image"])

    def test_gateway_is_external_without_a_direct_public_network(self) -> None:
        resolved = _resolved_compose()
        networks = resolved["networks"]
        self.assertTrue(networks["base-screening-egress"]["external"])
        self.assertNotIn("public-egress", networks)
        self.assertNotIn("base-screening-egress", resolved["services"])
        self.assertNotIn(
            "base-screening-egress", resolved["services"]["api"]["networks"]
        )
        for role in ("triage-worker",):
            service = resolved["services"][role]
            self.assertNotIn("base-screening-egress", service.get("depends_on", {}))
            self.assertEqual(
                service["environment"]["AELEV_BSS_EGRESS_GATEWAY_URL"],
                "https://public-egress-gateway:8080",
            )
            self.assertTrue(
                any(
                    mount["target"] == "/run/secrets/egress" and mount["read_only"]
                    for mount in service["volumes"]
                )
            )

    def test_default_profile_keeps_publication_running_beside_paused_triage(
        self,
    ) -> None:
        services = set(_resolved_compose(include_profiles=False)["services"])
        self.assertEqual(
            services,
            {
                "migrator",
                "api",
                "ui",
                "telemetry-sender",
                "triage-worker",
                "outbox-publisher",
                "topic-provisioner",
            },
        )

    def test_intake_profile_materializes_queue_without_processing_it(self) -> None:
        services = set(
            _resolved_compose(include_profiles=False, profiles=("intake",))["services"]
        )
        self.assertEqual(
            services,
            {
                "migrator",
                "api",
                "ui",
                "telemetry-sender",
                "triage-worker",
                "outbox-publisher",
                "topic-provisioner",
                "delta-consumer",
                "policy-projection-consumer",
            },
        )
        self.assertIn("outbox-publisher", services)

    def test_migrator_overrides_the_application_entrypoint(self) -> None:
        migrator = _resolved_compose(include_profiles=False)["services"]["migrator"]
        self.assertEqual(
            migrator["entrypoint"], ["python", "-m", "base_screening.schema_release"]
        )
        self.assertEqual(migrator["command"], ["upgrade"])

    def test_platform_status_probes_have_owner_unique_network_aliases(self) -> None:
        services = _resolved_compose()["services"]
        self.assertIn(
            "base-screening-api",
            services["api"]["networks"]["operator-access"]["aliases"],
        )
        self.assertEqual(
            services["ui"]["networks"]["operator-access"]["aliases"],
            ["base-screening-ui"],
        )
        self.assertEqual(
            services["telemetry-sender"]["networks"]["telemetry"]["aliases"],
            ["base-screening-telemetry-sender"],
        )
        self.assertNotIn("operator-access", services["telemetry-sender"]["networks"])
        self.assertIn("telemetry-uplink", services["telemetry-sender"]["networks"])
        self.assertEqual(
            services["api"]["environment"]["AELEV_BSS_OTLP_HTTP_ENDPOINT"],
            "test",
        )

    def test_dashboard_publication_is_owner_scoped_and_one_shot(self) -> None:
        services = _resolved_compose()["services"]
        dashboard = services["dashboard-publisher"]

        self.assertEqual(dashboard["profiles"], ["provision"])
        self.assertEqual(dashboard["restart"], "no")
        self.assertEqual(
            dashboard["entrypoint"],
            ["python", "-m", "base_screening.dashboard_publisher"],
        )
        self.assertEqual(
            dashboard["environment"]["AELEV_BSS_GRAFANA_FOLDER_UID"], "test"
        )
        self.assertEqual(dashboard["group_add"], ["20"])
        self.assertEqual(dashboard["networks"], {"operator-access": None})
        self.assertIn(
            "/run/secrets/grafana",
            [mount["target"] for mount in dashboard["volumes"]],
        )

    def test_telemetry_shutdown_allows_its_own_bounded_child_cleanup(self) -> None:
        sender = _resolved_compose()["services"]["telemetry-sender"]
        self.assertEqual(sender["stop_grace_period"], "1m0s")

    def test_runtime_roles_pass_only_the_selected_role_to_the_image(self) -> None:
        services = _resolved_compose()["services"]
        expected = {
            "api": "api",
            "delivery-worker": "delivery-worker",
            "snapshot-recovery-worker": "snapshot-recovery-worker",
            "delta-consumer": "consumer",
            "outbox-publisher": "outbox-publisher",
            "triage-worker": "triage-worker",
            "policy-projection-consumer": "policy-projection-consumer",
            "topic-provisioner": "topic-provisioner",
        }
        for service, role in expected.items():
            self.assertEqual(services[service]["command"], [role], service)

    def test_restart_policy_distinguishes_one_shot_roles(self) -> None:
        services = _resolved_compose()["services"]
        self.assertTrue(ONE_SHOT.issubset(services))
        for name, service in services.items():
            expected = "no" if name in ONE_SHOT else "on-failure:3"
            if name == "telemetry-sender":
                expected = "on-failure:3"
                self.assertEqual(
                    service["healthcheck"]["test"],
                    ["CMD", "python", "-S", "/opt/aelev/delivery_health.py"],
                )
            self.assertEqual(service.get("restart"), expected, name)

    def test_restart_budgets_remain_independent_for_every_permanent_role(self) -> None:
        parameters = {
            "delivery-worker": "DELIVERY",
            "snapshot-recovery-worker": "SNAPSHOT_RECOVERY",
            "api": "API",
            "delta-consumer": "CONSUMER",
            "outbox-publisher": "OUTBOX",
            "triage-worker": "TRIAGE",
            "policy-projection-consumer": "POLICY_PROJECTION",
            "ui": "UI",
            "status-publisher": "STATUS",
            "telemetry-sender": "TELEMETRY",
        }
        for role, parameter in parameters.items():
            with self.subTest(role=role):
                services = _resolved_compose(
                    restart_policies={f"AELEV_BSS_{parameter}_RESTART_POLICY": "no"}
                )["services"]
                for name, service in services.items():
                    expected = (
                        "no" if name in ONE_SHOT or name == role else "on-failure:3"
                    )
                    self.assertEqual(service["restart"], expected, (role, name))

    def test_outbox_waits_for_owned_topic_provisioning(self) -> None:
        services = _resolved_compose()["services"]
        provisioner = services["topic-provisioner"]
        self.assertEqual(provisioner["restart"], "no")
        self.assertEqual(
            services["outbox-publisher"]["depends_on"]["topic-provisioner"][
                "condition"
            ],
            "service_completed_successfully",
        )
        self.assertTrue(
            any(
                mount["target"] == "/run/secrets/kafka-admin"
                for mount in provisioner["volumes"]
            )
        )
        self.assertFalse(
            any(
                mount["target"] == "/run/secrets/kafka-admin"
                for mount in services["outbox-publisher"]["volumes"]
            )
        )

    def test_remote_gateway_route_is_owned_without_provider_container(self) -> None:
        resolved = _resolved_compose(remote=True)
        network = resolved["networks"]["base-screening-egress"]
        self.assertFalse(network.get("external", False))
        self.assertFalse(network.get("internal", False))
        self.assertEqual(network["name"], "test-owned-egress-route")
        self.assertEqual(
            resolved["services"]["api"]["environment"]["AELEV_BSS_EGRESS_GATEWAY_URL"],
            "https://gateway.invalid:18497",
        )
        self.assertNotIn("base-screening-egress", resolved["services"])


if __name__ == "__main__":
    unittest.main()
