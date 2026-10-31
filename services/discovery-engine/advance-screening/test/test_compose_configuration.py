"""Read-only configuration check; Docker daemon is not required."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


OWNER = "advance-screening"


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


def test_grafana_publisher_has_only_its_own_deployment_secret() -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "provision",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env={
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
        },
        capture_output=True,
        text=True,
        check=True,
    )
    service = _logical_model(json.loads(result.stdout))["services"][
        "dashboard-publisher"
    ]
    assert set(service["networks"]) == {"operator"}
    assert {mount["target"] for mount in service["volumes"]} == {"/run/secrets/grafana"}
    assert all(mount["read_only"] for mount in service["volumes"])
    assert all(key.startswith("AELEV_ASC_GRAFANA_") for key in service["environment"])
    assert service["environment"]["AELEV_ASC_GRAFANA_FOLDER_UID"] == "advance-screening"
    assert service["restart"] == "no"


def test_topic_deployment_image_and_protocol_are_independent_of_queue_roles() -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "provisioning",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env={
            **{
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
            },
            "AELEV_ASC_TOPIC_PROVISIONER_IMAGE": "aelev/test-provisioner:local",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = _logical_model(json.loads(result.stdout))["services"]
    deployment = services["topic-provisioner"]
    assert deployment["image"] == "aelev/test-provisioner:local"
    assert deployment["environment"]["AELEV_ASC_ENVIRONMENT"] == "local"
    assert deployment["environment"]["AELEV_ASC_KAFKA_SECURITY_PROTOCOL"] == (
        services["api"]["environment"]["AELEV_ASC_KAFKA_SECURITY_PROTOCOL"]
    )
    assert set(deployment["networks"]) == {"events"}
    assert {mount["target"] for mount in deployment["volumes"]} == {
        "/run/secrets/kafka-admin"
    }
    assert all(mount["read_only"] for mount in deployment["volumes"])
    assert "worker" not in services and "outbox" not in services


def test_default_compose_cannot_start_domain_roles() -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("AELEV_", "COMPOSE_", "VITE_"))
    }
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    config = _logical_model(json.loads(result.stdout))
    assert set(config["services"]) == {"migrator", "api", "ui", "telemetry-sender"}
    assert config["services"]["api"]["environment"]["AELEV_ASC_MODE"] == "SERVICE"
    assert config["services"]["api"]["stop_grace_period"] == "1m0s"
    assert config["services"]["api"]["build"]["context"] == str(ROOT)
    sender = config["services"]["telemetry-sender"]
    assert sender["stop_grace_period"] == "1m0s"
    assert sender["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-S",
        "/opt/aelev/delivery_health.py",
    ]
    assert sender["restart"] == "on-failure:3"


@pytest.mark.parametrize("connection_profile", ["local", "remote"])
def test_all_permanent_roles_have_a_finite_default_restart_policy(
    connection_profile: str,
) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "*",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env={
            **{
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
            },
            "AELEV_ASC_COMPUTE_CONNECTION_PROFILE": connection_profile,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = _logical_model(json.loads(result.stdout))["services"]
    permanent = {
        "api",
        "ui",
        "consumer",
        "worker",
        "trainer",
        "outbox",
        "durable-delivery",
        "status-publisher",
        "telemetry-sender",
    }
    assert permanent <= services.keys()
    for role, value in services.items():
        assert value["restart"] == ("on-failure:3" if role in permanent else "no"), role


@pytest.mark.parametrize("policy", ["no", "on-failure:1"])
def test_publisher_preserves_its_smaller_restart_budget(policy: str) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "ui",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env={
            **{
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
            },
            "AELEV_ASC_STATUS_RESTART_POLICY": policy,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = _logical_model(json.loads(result.stdout))["services"]
    assert services["status-publisher"]["restart"] == policy
    assert services["api"]["restart"] == "on-failure:3"


def test_trainer_is_explicit_runtime_with_no_kafka_identity_or_model_write() -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is checked on the host")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.example",
            "--profile",
            "runtime",
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        env={
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("AELEV_", "COMPOSE_", "VITE_"))
        },
    )
    services = _logical_model(json.loads(result.stdout))["services"]
    trainer = services["trainer"]
    assert trainer["command"] == ["trainer"]
    assert set(trainer["networks"]) == {"data", "telemetry"}
    assert {volume["target"] for volume in trainer["volumes"]} == {
        "/run/secrets/database",
        "/run/secrets/telemetry/client",
        "/run/model",
        "/run/qwen",
        "/run/training/requests",
        "/run/training/results",
    }
    assert all(
        volume.get("read_only", False) == (volume["target"] != "/run/training/requests")
        for volume in trainer["volumes"]
    )
    assert trainer["environment"]["AELEV_ASC_LORA_VALIDATION_CONFIRMED"] == "false"
    assert trainer["read_only"] is True
    for role in ("consumer", "worker", "outbox", "durable-delivery", "trainer"):
        probe = services[role]["healthcheck"]
        assert probe["test"] == [
            "CMD",
            "python",
            "-S",
            "-m",
            "advance_screening.health_signal",
        ]
        assert probe["timeout"] == "5s"
        assert services[role]["environment"]["AELEV_ASC_HEALTH_ROLE"] == role


def test_model_mount_excludes_private_native_runtime() -> None:
    settings = dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    )
    model_root = (ROOT / settings["AELEV_ASC_MODEL_ROOT"]).resolve()
    native_root = (ROOT / "models" / "host-runtime").resolve()
    assert model_root == ROOT / "models" / "releases"
    assert model_root not in native_root.parents
