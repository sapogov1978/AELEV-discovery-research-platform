"""Semantic deployment inputs reject unsafe scope before any remote operation."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from advance_screening.installation_plan import Plan


def public_plan() -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": "75c2e784-dccd-47af-aeb7-cf5f8c627f65",
        "environment": "local",
        "images": {
            name: (
                "aelev/" + name + "@sha256:" + "a" * 64
                if name in {"installer", "compute"}
                else "aelev/" + name + ":test"
            )
            for name in (
                "runtime",
                "ui",
                "installer",
                "compute",
                "sender",
                "postgresql_operator",
                "spire_runtime",
                "spire_operator",
                "gateway_operator",
            )
        },
        "control": {
            "project": "asc-control",
            "api_url": "http://127.0.0.1:18185",
            "ui_url": "http://127.0.0.1:18085",
        },
        "compute": {
            "project": "asc-compute",
            "url": "https://compute.example.invalid:18190",
            "backend": "cpu",
            "training": False,
        },
        "postgresql": {
            "addresses": [
                {"host": f"db-{node}.example.invalid", "port": 5432}
                for node in range(1, 4)
            ],
            "management_addresses": [
                {"host": f"db-{node}.example.invalid", "port": 8008}
                for node in range(1, 4)
            ],
            "database": "advance_screening",
            "role": "advance_screening",
            "admin_role": "deployment_admin",
        },
        "kafka": {
            "addresses": [{"host": "kafka.example.invalid", "port": 9092}],
            "protocol": "PLAINTEXT",
        },
        "identity": {
            "public_url": "https://identity.example.invalid",
            "operator_url": "https://identity.example.invalid",
        },
        "observability": {
            "platform_url": "https://platform.example.invalid",
            "grafana_url": "https://grafana.example.invalid",
            "delivery_url": "https://delivery.example.invalid",
        },
        "spire": {
            "project": "identity-provider",
            "trust_domain": "local.example.invalid",
            "address": {"host": "spire.example.invalid", "port": 8081},
        },
        "gateway_url": "https://gateway.example.invalid",
        "actor": "deployment-operator",
    }


def test_one_owner_input_round_trips_without_runtime_env() -> None:
    value = Plan.model_validate(public_plan())
    assert value.owner == "advance-screening"
    assert value.compute.backend == "cpu"
    assert Plan.model_validate(value.public()) == value
    assert "AELEV_ASC_DATABASE_SECRET_ROOT" not in value.public()
    assert "access_subnet" not in value.public()["compute"]
    assert (
        value.agent_container_name("control")
        == "aelev_infrastructure_spire_advance_screening_control_agent"
    )
    assert (
        value.agent_container_name("compute")
        == "aelev_infrastructure_spire_advance_screening_compute_agent"
    )
    assert value.agent_compose_project("control") == (
        "aelev_infrastructure_spire_advance_screening_control_identity"
    )
    assert value.agent_compose_project("compute") == (
        "aelev_infrastructure_spire_advance_screening_compute_identity"
    )


@pytest.mark.parametrize(
    "subnet", ["10.253.39.0/24", "172.16.250.0/28", "192.168.250.0/29"]
)
def test_explicit_compute_subnet_round_trips_without_selecting_control_routes(
    subnet: str,
) -> None:
    raw = public_plan()
    raw["compute"]["access_subnet"] = subnet
    plan = Plan.model_validate(raw)
    assert plan.public()["compute"]["access_subnet"] == subnet
    assert plan.networks.access is None and plan.networks.telemetry is None
    assert Plan.model_validate(plan.public()) == plan


@pytest.mark.parametrize(
    "subnet",
    [
        "0.0.0.0/0",
        "8.8.8.0/24",
        "10.0.0.0/16",
        "10.0.0.1/24",
        "10.0.0.1/32",
        "fd00::/64",
    ],
)
def test_compute_does_not_accept_a_large_public_or_noncanonical_subnet(
    subnet: str,
) -> None:
    raw = public_plan()
    raw["compute"]["access_subnet"] = subnet
    with pytest.raises(ValidationError, match="NETWORK_SUBNET_INVALID"):
        Plan.model_validate(raw)


@pytest.mark.parametrize("field", ["password", "shell_command", "env", "volumes"])
def test_no_secret_or_generic_command_fields(field: str) -> None:
    raw = public_plan()
    raw[field] = "not-accepted"
    with pytest.raises(ValidationError):
        Plan.model_validate(raw)


def test_boolean_is_not_schema_version_one() -> None:
    raw = public_plan()
    raw["schema_version"] = True
    with pytest.raises(ValidationError, match="VERSION_INVALID"):
        Plan.model_validate(raw)


def test_cannot_adopt_provider_project() -> None:
    raw = public_plan()
    raw["compute"]["project"] = raw["spire"]["project"]
    with pytest.raises(ValidationError, match="PROJECTS_MUST_BE_SEPARATE"):
        Plan.model_validate(raw)


def test_database_role_never_inherits_admin_scope() -> None:
    raw = public_plan()
    raw["postgresql"]["role"] = raw["postgresql"]["admin_role"]
    with pytest.raises(ValidationError, match="SQL_SCOPE_INVALID"):
        Plan.model_validate(raw)


@pytest.mark.parametrize(
    "address",
    [
        "https://127.0.0.1:18190",
        "http://compute.example.invalid",
        "https://name:secret@compute.example.invalid",
        "https://compute.example.invalid/path",
    ],
)
def test_compute_requires_exact_https_dns_origin(address: str) -> None:
    raw = public_plan()
    raw["compute"]["url"] = address
    with pytest.raises(ValidationError):
        Plan.model_validate(raw)


def test_local_host_route_is_exact_and_declared() -> None:
    raw = public_plan()
    raw["host_gateway_aliases"] = ["identity.example.invalid", "db-1.example.invalid"]
    assert len(Plan.model_validate(raw).host_gateway_aliases) == 2
    raw["host_gateway_aliases"] = ["compute.example.invalid"]
    with pytest.raises(ValidationError, match="LOCAL_ROUTING_INVALID"):
        Plan.model_validate(raw)


def test_test_environment_still_requires_kafka_tls() -> None:
    raw = public_plan()
    raw["environment"] = "test"
    with pytest.raises(ValidationError, match="KAFKA_TLS_REQUIRED"):
        Plan.model_validate(raw)


def test_production_requires_approved_images_and_no_local_route() -> None:
    raw = public_plan()
    raw["environment"] = "production"
    raw["kafka"]["protocol"] = "SSL"
    raw["control"]["api_url"] = "https://control.example.invalid:18185"
    raw["control"]["ui_url"] = "https://control.example.invalid:18085"
    with pytest.raises(ValidationError, match="APPROVED_IMAGE_DIGEST_REQUIRED"):
        Plan.model_validate(raw)
    raw["images"] = {
        name: "aelev/" + name + "@sha256:" + "a" * 64 for name in raw["images"]
    }
    assert Plan.model_validate(raw).environment == "production"
    raw["host_gateway_aliases"] = ["identity.example.invalid"]
    with pytest.raises(ValidationError, match="LOCAL_ROUTING_FORBIDDEN"):
        Plan.model_validate(raw)


@pytest.mark.parametrize("role", ["installer", "compute"])
@pytest.mark.parametrize("environment", ["local", "test", "production"])
def test_compute_station_always_requires_exact_image(
    role: str, environment: str
) -> None:
    raw = public_plan()
    raw["environment"] = environment
    raw["kafka"]["protocol"] = "SSL"
    raw["images"][role] = "aelev/" + role + ":mutable"
    if environment == "production":
        raw["control"]["api_url"] = "https://control.example.invalid:18185"
        raw["control"]["ui_url"] = "https://control.example.invalid:18085"
    with pytest.raises(ValidationError, match="COMPUTE_PINNED_IMAGE_REQUIRED"):
        Plan.model_validate(raw)


def test_control_plaintext_is_only_loopback() -> None:
    raw = public_plan()
    raw["control"]["bind_address"] = "0.0.0.0"
    with pytest.raises(ValidationError, match="LOOPBACK_HTTP_REQUIRED"):
        Plan.model_validate(raw)


def test_short_ttl_is_only_explicit_test_environment() -> None:
    raw = public_plan()
    raw["spire"]["ttl_seconds"] = 20
    with pytest.raises(ValidationError, match="SPIRE_TTL_INVALID"):
        Plan.model_validate(raw)
    raw["environment"] = "test"
    raw["kafka"]["protocol"] = "SSL"
    assert Plan.model_validate(raw).spire.ttl_seconds == 20


@pytest.mark.parametrize("field", ["database", "role"])
def test_database_operator_cannot_target_a_foreign_namespace(field: str) -> None:
    raw = public_plan()
    raw["postgresql"][field] = "policy_management"
    with pytest.raises(ValidationError, match="SQL_OWNER_NAMESPACE_REQUIRED"):
        Plan.model_validate(raw)


@pytest.mark.parametrize("field", ["addresses", "management_addresses"])
def test_postgresql_requires_three_distinct_members(field: str) -> None:
    raw = public_plan()
    raw["postgresql"][field][1] = raw["postgresql"][field][0]
    with pytest.raises(ValidationError, match="POSTGRESQL_DUPLICATE_MEMBER"):
        Plan.model_validate(raw)


def test_different_public_hosts_do_not_hide_a_bind_port_conflict() -> None:
    raw = public_plan()
    raw["control"].update(
        api_url="https://api.example.invalid", ui_url="https://ui.example.invalid"
    )
    with pytest.raises(ValidationError, match="CONTROL_PORT_CONFLICT"):
        Plan.model_validate(raw)


def test_explicit_networks_require_a_small_nonoverlapping_private_pair() -> None:
    raw = public_plan()
    raw["networks"] = {"access": "172.16.250.0/28", "telemetry": "172.16.250.16/28"}
    assert Plan.model_validate(raw).networks.access == "172.16.250.0/28"
    raw["networks"]["telemetry"] = "172.16.250.0/28"
    with pytest.raises(ValidationError, match="SUBNETS_OVERLAP"):
        Plan.model_validate(raw)
    del raw["networks"]["telemetry"]
    with pytest.raises(ValidationError, match="NETWORK_PAIR_REQUIRED"):
        Plan.model_validate(raw)


def test_image_credentials_are_not_a_public_plan_field() -> None:
    raw = public_plan()
    raw["images"]["runtime"] = "user:credential@registry.example.invalid/image"
    with pytest.raises(ValidationError, match="IMAGE_REFERENCE_INVALID"):
        Plan.model_validate(raw)
