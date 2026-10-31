"""Service-owned Compose checks for zone-ingestion."""

from __future__ import annotations

import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_PATH = SERVICE_ROOT / "compose.yml"


OWNER = "zone-ingestion"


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
    *, remote: bool = False, restart_policy: str | None = None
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
            "AELEV_ZIS_KAFKA_BOOTSTRAP_SERVERS": "kafka.invalid:9093",
            "AELEV_ZIS_OIDC_ISSUER": "https://identity.invalid/realms/aelev",
            "AELEV_ZIS_OIDC_JWKS_URL": (
                "https://identity.invalid/realms/aelev/protocol/openid-connect/certs"
            ),
            "AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL": (
                "https://gateway.invalid:18497"
                if remote
                else "https://public-egress-gateway:8080"
            ),
            "AELEV_ZIS_EGRESS_NETWORK_EXTERNAL": "false" if remote else "true",
            "AELEV_ZIS_EGRESS_NETWORK": (
                "test-owned-egress-route" if remote else "test-provider-access"
            ),
            "AELEV_ZIS_COMPOSE_PROJECT": "aelev-zone-ingestion-test",
            "AELEV_ZIS_OPERATOR_HTTP_PORT": "18181",
            "AELEV_ZIS_SERVICE_UI_PORT": "18083",
            "AELEV_ZIS_SECRET_GID": "10001",
            "AELEV_ZIS_PRESENTATION_UI_SECRET_GID": "10001",
            "AELEV_ZIS_PRESENTATION_UI_PROVISION_UID": "10001",
            "AELEV_ZIS_PRESENTATION_UI_MEMORY_LIMIT": "128m",
            "AELEV_ZIS_TELEMETRY_SECRET_GID": "10001",
            "AELEV_ZIS_TELEMETRY_MEMORY_LIMIT": "256m",
            "AELEV_ZIS_TELEMETRY_SUBNET": "10.253.30.0/24",
            "AELEV_ZIS_GRAFANA_SECRET_GID": "10001",
        }
    )
    if restart_policy is not None:
        environment["AELEV_ZIS_RESTART_POLICY"] = restart_policy
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-f",
            str(COMPOSE_PATH),
            "--profile",
            "*",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=SERVICE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return _logical_model(json.loads(result.stdout))


class ZoneIngestionComposeTest(unittest.TestCase):
    def test_build_contexts_are_service_local(self) -> None:
        services = _resolved_compose()["services"]
        self.assertEqual(services["api"]["build"]["context"], str(SERVICE_ROOT))
        self.assertEqual(services["ui"]["build"]["context"], str(SERVICE_ROOT / "ui"))

    def test_owned_environment_uses_zis_prefix(self) -> None:
        source = COMPOSE_PATH.read_text(encoding="utf-8")
        variables = set(re.findall(r"AELEV_[A-Z0-9_]+", source))
        self.assertTrue(variables)
        self.assertEqual(
            [],
            sorted(name for name in variables if not name.startswith("AELEV_ZIS_")),
        )

    def test_gateway_is_external_without_a_direct_public_network(self) -> None:
        model = _resolved_compose()
        self.assertTrue(model["networks"]["zone-egress"]["external"])
        self.assertNotIn("public-egress", model["networks"])
        self.assertNotIn("zone-regular-egress", model["services"])
        worker = model["services"]["worker"]
        self.assertEqual(
            worker["environment"]["AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL"],
            "https://public-egress-gateway:8080",
        )
        self.assertTrue(
            any(
                mount["target"] == "/run/secrets/egress" and mount["read_only"]
                for mount in worker["volumes"]
            )
        )

    def test_restart_policy_distinguishes_migration(self) -> None:
        services = _resolved_compose()["services"]
        self.assertIn("migrator", services)
        for name, service in services.items():
            expected = (
                "no"
                if name
                in {
                    "database-identity-preparer",
                    "dashboard-publisher",
                    "migrator",
                    "oidc-provision",
                    "status-provision",
                    "telemetry-data-init",
                    "topic-provisioner",
                }
                else "on-failure:3"
            )
            if name == "telemetry-sender":
                expected = "on-failure:3"
                self.assertEqual(
                    service["healthcheck"]["test"],
                    ["CMD", "python", "-S", "/opt/aelev/delivery_health.py"],
                )
            self.assertEqual(service.get("restart"), expected, name)

    def test_existing_budget_can_be_held_without_changing_sender_history(self) -> None:
        services = _resolved_compose(restart_policy="no")["services"]
        for name in (
            "api",
            "worker",
            "publisher",
            "temporary-zone-consumer",
            "operator-ingress",
            "ui",
            "status-publisher",
        ):
            self.assertEqual(services[name]["restart"], "no")
        self.assertEqual(services["telemetry-sender"]["restart"], "on-failure:3")

    def test_worker_probes_read_local_progress_without_application_or_network(
        self,
    ) -> None:
        services = _resolved_compose()["services"]
        for name in ("api", "worker", "publisher", "temporary-zone-consumer"):
            service = services[name]
            self.assertEqual(service["environment"]["AELEV_ZIS_HEALTH_ROLE"], name)
            self.assertEqual(
                service["healthcheck"]["test"],
                [
                    "CMD",
                    "python",
                    "-S",
                    "/opt/aelev/src/zone_ingestion/local_health.py",
                ],
            )

    def test_provider_networks_are_explicit_and_operator_network_is_owned(self) -> None:
        model = _resolved_compose()
        for name in ("database", "object-storage", "events", "identity"):
            self.assertTrue(model["networks"][name]["external"], name)
        self.assertFalse(model["networks"]["operator-access"].get("external", False))

    def test_remote_gateway_route_is_owned_without_provider_container(self) -> None:
        resolved = _resolved_compose(remote=True)
        network = resolved["networks"]["zone-egress"]
        self.assertFalse(network.get("external", False))
        self.assertFalse(network.get("internal", False))
        self.assertEqual(network["name"], "test-owned-egress-route")
        self.assertNotIn("zone-regular-egress", resolved["services"])
        self.assertEqual(
            resolved["services"]["worker"]["environment"][
                "AELEV_ZIS_REGULAR_EGRESS_GATEWAY_URL"
            ],
            "https://gateway.invalid:18497",
        )

    def test_secrets_are_mounted_as_files(self) -> None:
        services = _resolved_compose()["services"]
        worker = services["worker"]
        publisher = services["publisher"]
        for service in (worker, publisher):
            environment = service["environment"]
            self.assertNotIn("AELEV_ZIS_S3_ACCESS_KEY", environment)
            self.assertNotIn("AELEV_ZIS_S3_SECRET_KEY", environment)
            self.assertEqual(
                environment["AELEV_ZIS_S3_ACCESS_KEY_FILE"],
                "/run/secrets/object-storage/access-key",
            )
        self.assertNotIn("AELEV_ZIS_ICANN_CZDS_CREDENTIALS_JSON", worker["environment"])
        self.assertEqual(
            worker["environment"]["AELEV_ZIS_ICANN_CZDS_CREDENTIALS_JSON_FILE"],
            "/run/secrets/icann/czds-credentials.json",
        )
        self.assertNotIn("delivery-worker", services)

    def test_owned_topics_are_provisioned_before_kafka_roles(self) -> None:
        services = _resolved_compose()["services"]
        provisioner = services["topic-provisioner"]
        self.assertEqual(
            provisioner["command"],
            ["python", "-m", "zone_ingestion.runtime", "topic-provisioner"],
        )
        self.assertEqual(provisioner["networks"], {"events": None})
        self.assertNotIn("AELEV_ZIS_DATABASE_URL_FILE", provisioner["environment"])
        self.assertIn(
            "/run/secrets/kafka-admin",
            [mount["target"] for mount in provisioner["volumes"]],
        )
        self.assertEqual(
            services["publisher"]["depends_on"]["topic-provisioner"]["condition"],
            "service_completed_successfully",
        )
        self.assertNotIn("AELEV_ZIS_TOPIC_RETENTION_MS", provisioner["environment"])
        self.assertNotIn("AELEV_ZIS_TOPIC_RETENTION_BYTES", provisioner["environment"])

    def test_api_inspects_owned_topics_with_a_separate_reader_identity(self) -> None:
        api = _resolved_compose()["services"]["api"]
        self.assertIn("events", api["networks"])
        self.assertIn(
            "/run/secrets/kafka-reader",
            [mount["target"] for mount in api["volumes"]],
        )
        self.assertNotIn(
            "/run/secrets/kafka-admin",
            [mount["target"] for mount in api["volumes"]],
        )
        self.assertEqual(
            api["environment"]["AELEV_ZIS_KAFKA_READER_CLIENT_KEY_PATH"],
            "/run/secrets/kafka-reader/client.key",
        )

    def test_platform_ui_publication_is_service_owned(self) -> None:
        services = _resolved_compose()["services"]
        publisher = services["status-publisher"]
        provision = services["status-provision"]
        oidc_provision = services["oidc-provision"]
        self.assertEqual(publisher["profiles"], ["ui"])
        self.assertEqual(provision["profiles"], ["provision"])
        self.assertEqual(oidc_provision["profiles"], ["provision"])
        self.assertIn(
            "/var/lib/aelev-status",
            [mount["target"] for mount in publisher["volumes"]],
        )
        self.assertNotIn(
            "/run/secrets/status-admin",
            [mount["target"] for mount in publisher["volumes"]],
        )
        self.assertIn(
            "/run/secrets/status-admin",
            [mount["target"] for mount in oidc_provision["volumes"]],
        )
        self.assertEqual(
            services["ui"]["build"]["args"]["VITE_KEYCLOAK_CLIENT_ID"],
            "test",
        )

    def test_observability_delivery_and_dashboard_are_service_owned(self) -> None:
        model = _resolved_compose()
        services = model["services"]
        sender = services["telemetry-sender"]
        dashboard = services["dashboard-publisher"]
        self.assertEqual(
            sender["networks"],
            {"operator-access": {}, "telemetry": {"aliases": ["telemetry-sender"]}},
        )
        self.assertEqual(sender["depends_on"]["api"]["condition"], "service_healthy")
        self.assertIn(
            "/var/lib/delivery",
            [mount["target"] for mount in sender["volumes"]],
        )
        self.assertEqual(dashboard["profiles"], ["provision"])
        self.assertEqual(
            dashboard["environment"]["AELEV_ZIS_GRAFANA_FOLDER_UID"], "test"
        )
        self.assertIn(
            "/run/secrets/grafana",
            [mount["target"] for mount in dashboard["volumes"]],
        )
        self.assertTrue(model["networks"]["telemetry"]["internal"])
        self.assertEqual(
            model["networks"]["telemetry"]["ipam"]["config"][0]["subnet"],
            "10.253.30.0/24",
        )
        for name in ("api", "worker", "publisher"):
            runtime = services[name]
            self.assertEqual(
                runtime["environment"]["AELEV_ZIS_OTLP_HTTP_ENDPOINT"], "test"
            )
            self.assertIn("telemetry", runtime["networks"])
            self.assertIn(
                "/run/secrets/telemetry/client",
                [mount["target"] for mount in runtime["volumes"]],
            )
        config_mount = next(
            mount for mount in sender["volumes"] if mount["target"] == "/etc/aelev"
        )
        self.assertTrue(config_mount["read_only"])


if __name__ == "__main__":
    unittest.main()
