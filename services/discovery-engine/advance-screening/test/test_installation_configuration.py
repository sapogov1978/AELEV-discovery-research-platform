"""Compile the real shipped Compose without a daemon or any working secrets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_installation_plan import public_plan

from advance_screening.dashboard_publisher import (
    GrafanaClient,
    GrafanaError,
    grafana_scope,
)
from advance_screening.installation_configuration import (
    control_model,
    environment,
    frontend,
    observation_files,
)
from advance_screening.installation_inventory import ROLES
from advance_screening.installation_plan import Plan

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def resolved() -> dict[str, Any]:
    if shutil.which("docker") is None:
        pytest.skip("Compose CLI required, no daemon is used")
    variables = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_"))
    }
    variables.update(environment(Plan.model_validate(public_plan())))
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--profile",
            "*",
            "-f",
            str(ROOT / "compose.source.yml"),
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        env=variables,
        check=True,
        capture_output=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def test_canonical_recipe_requires_no_handwritten_env(resolved: dict[str, Any]) -> None:
    plan = Plan.model_validate(public_plan())
    compiled = control_model(resolved, plan, {})
    assert len(compiled["services"]) == len(resolved["services"])
    assert all("build" not in value for value in compiled["services"].values())
    assert all(
        mount["type"] == "volume"
        for value in compiled["services"].values()
        for mount in value["volumes"]
    )
    assert all(value["external"] for value in compiled["volumes"].values())
    assert all(
        compiled["services"]["advance-screening-" + role]["restart"] == "no"
        for role in ROLES
    )
    assert all("ipam" not in value for value in compiled["networks"].values())
    assert not any(name.startswith("x-") for name in compiled)
    for value in compiled["services"].values():
        assert value["labels"]["io.aelev.installation"] == plan.installation_id
        if value.get("restart") != "no":
            assert not any(
                mount["target"] == "/run/secrets/status-admin"
                for mount in value["volumes"]
            )
    assert (
        resolved["services"]["advance-screening-worker"]["volumes"][0]["type"] == "bind"
    )


def test_svid_is_only_the_ephemeral_public_output(resolved: dict[str, Any]) -> None:
    plan = Plan.model_validate(public_plan())
    compiled = control_model(resolved, plan, {})
    definition = compiled["volumes"]["advance-screening-spire-control-svid"]
    assert definition == {
        "name": plan.agent_project("control") + "_svid",
        "external": True,
    }
    for name in ("advance-screening-worker", "advance-screening-trainer"):
        mounts = compiled["services"][name]["volumes"]
        assert next(item for item in mounts if item["target"] == "/run/qwen/svid")[
            "read_only"
        ]
        assert not any(item["target"].startswith("/run/training") for item in mounts)


def test_local_status_identity_uses_ingress_without_changing_jwks() -> None:
    raw = public_plan()
    raw["identity"].update(
        public_url="https://127.0.0.1:18443",
        operator_url="https://keycloak:8443",
    )
    values = environment(Plan.model_validate(raw))
    assert values["AELEV_ASC_PRESENTATION_UI_IDENTITY_URL"] == (
        "https://keycloak:18443"
    )
    assert values["AELEV_ASC_OIDC_JWKS_URL"].startswith("https://keycloak:8443/")


def test_local_status_roles_keep_only_routes_for_their_actual_endpoints(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["identity"]["operator_url"] = "https://keycloak:8443"
    raw["observability"]["platform_url"] = "https://host.docker.internal:18082"
    compiled = control_model(resolved, Plan.model_validate(raw), {})
    expected = {
        "host.docker.internal": "host-gateway",
        "keycloak": "host-gateway",
    }
    for name in (
        "advance-screening-status-publisher",
        "advance-screening-status-provision",
    ):
        assert compiled["services"][name]["extra_hosts"] == expected
    assert all(
        not expected.keys() & service.get("extra_hosts", {}).keys()
        for name, service in compiled["services"].items()
        if name
        not in {
            "advance-screening-status-publisher",
            "advance-screening-status-provision",
        }
    )


def test_status_routes_do_not_replace_explicit_sql_routes(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["identity"]["operator_url"] = "https://keycloak:8443"
    raw["observability"]["platform_url"] = "https://host.docker.internal:18082"
    raw["host_gateway_aliases"] = ["db-1.example.invalid"]
    routes = {"db-1.example.invalid": "host-gateway"}
    compiled = control_model(resolved, Plan.model_validate(raw), routes)
    publisher = compiled["services"]["advance-screening-status-publisher"]
    assert publisher["extra_hosts"] == {
        **routes,
        "host.docker.internal": "host-gateway",
        "keycloak": "host-gateway",
    }


@pytest.mark.parametrize("route", [None, {"keycloak": "192.0.2.10"}])
def test_changed_canonical_status_route_is_rejected(
    resolved: dict[str, Any], route: Any
) -> None:
    raw = public_plan()
    raw["identity"]["operator_url"] = "https://keycloak:8443"
    service = resolved["services"]["advance-screening-status-publisher"]
    service.pop("extra_hosts", None)
    if route is not None:
        service["extra_hosts"] = route
    with pytest.raises(ValueError, match="ASC_INSTALL_LOCAL_STATUS_ROUTE_CHANGED"):
        control_model(resolved, Plan.model_validate(raw), {})


def test_status_roles_do_not_redirect_remote_endpoints(
    resolved: dict[str, Any],
) -> None:
    compiled = control_model(resolved, Plan.model_validate(public_plan()), {})
    for name in (
        "advance-screening-status-publisher",
        "advance-screening-status-provision",
    ):
        assert not compiled["services"][name].get("extra_hosts")


def test_local_sender_keeps_its_explicit_delivery_route(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["observability"]["delivery_url"] = "https://delivery:4318"
    plan = Plan.model_validate(raw)
    compiled = control_model(resolved, plan, {})
    sender = "advance-screening-telemetry-sender"
    assert compiled["services"][sender]["extra_hosts"] == {"delivery": "host-gateway"}
    assert all(
        "delivery" not in service.get("extra_hosts", {})
        for name, service in compiled["services"].items()
        if name != sender
    )


@pytest.mark.parametrize("profile", ["test", "production"])
def test_sender_does_not_inherit_local_route_outside_local(
    resolved: dict[str, Any], profile: str
) -> None:
    raw = public_plan()
    raw["environment"] = profile
    raw["kafka"]["protocol"] = "SSL"
    if profile == "production":
        raw["images"] = {
            name: (
                reference
                if "@sha256:" in reference
                else reference + "@sha256:" + "a" * 64
            )
            for name, reference in raw["images"].items()
        }
        raw["control"].update(
            api_url="https://control.example.invalid:18185",
            ui_url="https://control.example.invalid:18085",
        )
    raw["observability"]["delivery_url"] = "https://delivery:4318"
    compiled = control_model(resolved, Plan.model_validate(raw), {})
    assert not compiled["services"]["advance-screening-telemetry-sender"].get(
        "extra_hosts"
    )


def test_sender_does_not_redirect_a_remote_delivery_endpoint(
    resolved: dict[str, Any],
) -> None:
    compiled = control_model(resolved, Plan.model_validate(public_plan()), {})
    assert not compiled["services"]["advance-screening-telemetry-sender"].get(
        "extra_hosts"
    )


def test_sender_route_does_not_replace_explicit_sql_routes(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["observability"]["delivery_url"] = "https://delivery:4318"
    raw["host_gateway_aliases"] = ["db-1.example.invalid"]
    routes = {"db-1.example.invalid": "host-gateway"}
    compiled = control_model(resolved, Plan.model_validate(raw), routes)
    assert compiled["services"]["advance-screening-telemetry-sender"][
        "extra_hosts"
    ] == {**routes, "delivery": "host-gateway"}
    assert compiled["services"]["advance-screening-api"]["extra_hosts"] == routes
    assert routes == {"db-1.example.invalid": "host-gateway"}


def test_conflicting_sender_route_cannot_override_the_canonical_target(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["observability"]["delivery_url"] = "https://delivery:4318"
    raw["host_gateway_aliases"] = ["delivery"]
    with pytest.raises(ValueError, match="ASC_INSTALL_LOCAL_DELIVERY_ROUTE_CHANGED"):
        control_model(resolved, Plan.model_validate(raw), {"delivery": "192.0.2.10"})


@pytest.mark.parametrize("route", [None, {"delivery": "192.0.2.10"}])
def test_changed_canonical_sender_route_is_rejected(
    resolved: dict[str, Any], route: Any
) -> None:
    raw = public_plan()
    raw["observability"]["delivery_url"] = "https://delivery:4318"
    service = resolved["services"]["advance-screening-telemetry-sender"]
    service.pop("extra_hosts", None)
    if route is not None:
        service["extra_hosts"] = route
    with pytest.raises(ValueError, match="ASC_INSTALL_LOCAL_DELIVERY_ROUTE_CHANGED"):
        control_model(resolved, Plan.model_validate(raw), {})


def test_unknown_mount_is_rejected_not_carried_into_deployment(
    resolved: dict[str, Any],
) -> None:
    resolved["services"]["advance-screening-worker"]["volumes"].append(
        {
            "type": "bind",
            "source": "/var/run/docker.sock",
            "target": "/var/run/docker.sock",
        }
    )
    with pytest.raises(ValueError, match="UNKNOWN_HOST_MOUNT"):
        control_model(resolved, Plan.model_validate(public_plan()), {})


def test_https_uses_owned_frontend_not_an_open_http_api(
    resolved: dict[str, Any],
) -> None:
    raw = public_plan()
    raw["control"].update(
        api_url="https://control.example.invalid:18185",
        ui_url="https://control.example.invalid:18085",
        bind_address="0.0.0.0",
    )
    compiled = control_model(resolved, Plan.model_validate(raw), {})
    assert not compiled["services"]["advance-screening-api"].get("ports")
    assert {
        item["target"] for item in compiled["services"]["advance-screening-ui"]["ports"]
    } == {8443, 8444}
    assert {
        item["host_ip"]
        for item in compiled["services"]["advance-screening-ui"]["ports"]
    } == {"0.0.0.0"}
    rendered = frontend(Plan.model_validate(raw), (ROOT / "ui/nginx.conf").read_text())
    assert rendered.count("listen 8080;") == 1
    assert "listen 8443 ssl;" in rendered and "listen 8444 ssl;" in rendered
    assert "location = /metrics { return 404; }" in rendered


def test_ui_settings_are_not_baked_into_immutable_ui_image() -> None:
    plan = Plan.model_validate(public_plan())
    values = environment(plan)
    assert all(key.startswith("AELEV_ASC_") for key in values)
    assert values["AELEV_ASC_UI_OIDC_CLIENT_ID"].endswith("-ui")
    assert (
        plan.installation_id.replace("-", "") in values["AELEV_ASC_UI_OIDC_CLIENT_ID"]
    )
    assert values["AELEV_ASC_LORA_VALIDATION_CONFIRMED"] == "false"
    assert "password" not in json.dumps(values)


def test_observation_reuses_templates_and_separates_instances() -> None:
    plan = Plan.model_validate(public_plan())
    files = observation_files(
        plan,
        sender=json.loads((ROOT / "observability/sender.local.json").read_bytes()),
        prometheus=(ROOT / "observability/prometheus.yml").read_text(),
        rules=(ROOT / "observability/rules.yml").read_text(),
        dashboard=json.loads((ROOT / "observability/dashboard.json").read_bytes()),
    )
    assert plan.observability.delivery_url.encode() in files["sender.local.json"]
    assert (
        b"owner_instance: " + plan.installation_id.encode() in files["prometheus.yml"]
    )
    assert files["rules.yml"] == (ROOT / "observability/rules.yml").read_bytes()
    dashboard = json.loads(files["dashboard.json"])
    assert dashboard["uid"] == grafana_scope(plan.installation_id)[1]
    assert all(
        'owner_instance="' + plan.installation_id + '"' in target["expr"]
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
        if target.get("expr")
    )


def test_instance_scope_does_not_accept_the_legacy_or_other_folder() -> None:
    client = object.__new__(GrafanaClient)
    plan = Plan.model_validate(public_plan())
    folder, uid = grafana_scope(plan.installation_id)
    assert len(folder) <= 40 and len(uid) <= 40
    with pytest.raises(GrafanaError, match="EXACT_OWNER_SCOPE"):
        client.publish(folder, {"uid": uid})
    with pytest.raises(GrafanaError, match="EXACT_OWNER_SCOPE"):
        client.publish(
            "advance-screening",
            {"uid": "aelev-advance-screening"},
            installation_id=plan.installation_id,
        )
