"""Artifact integrity and service-root-only supply."""

import hashlib
import json
import re
import tomllib
from pathlib import Path

from advance_screening.contract_artifact import verify_contract_artifact

ROOT = Path(__file__).resolve().parents[1]


def test_python_checks_have_one_canonical_directory() -> None:
    assert not (ROOT / "tests").exists()
    assert not (ROOT / "host-runtime/test").exists()
    assert (ROOT / "test/host-runtime/test_installation.py").is_file()
    assert (ROOT / "test/test_learning_cycle.py").is_file()
    assert (ROOT / "model-lock.json").is_file()
    configuration = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert configuration["tool"]["pytest"]["ini_options"]["testpaths"] == ["test"]
    assert configuration["tool"]["pyright"]["include"] == ["src", "test"]
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "COPY test ./test" in dockerfile
    assert "COPY host-runtime ./host-runtime" in dockerfile
    assert 'CMD ["python", "-m", "pytest", "test"]' in dockerfile


def test_contract_artifact() -> None:
    verify_contract_artifact()


def test_only_selected_implementation_and_manifest_are_active() -> None:
    for name in (
        "tfidf",
        "model_admission",
        "model_classifier",
        "model_validation",
        "screening",
        "training_fit",
    ):
        assert not (ROOT / "src/advance_screening" / (name + ".py")).exists()
    assert not (ROOT / "test/model-comparison").exists()
    assert not (ROOT / "test/model-navigation").exists()
    model = json.loads((ROOT / "model-lock.json").read_text())
    assert {row["base_model"] for row in model["models"]} == {"Qwen/Qwen3-8B"}
    configuration = tomllib.loads((ROOT / "pyproject.toml").read_text())
    dependencies = configuration["project"]["dependencies"]
    assert not any(
        value.startswith(("numpy==", "safetensors==")) for value in dependencies
    )


def test_local_wheels_are_digest_pinned() -> None:
    lock = tomllib.loads((ROOT / "poetry.lock").read_text())
    for package in lock["package"]:
        if package["name"] in {"aelev-platform-ui-client", "aelev-service-support"}:
            artifact = package["files"][0]
            assert (
                "sha256:"
                + hashlib.sha256(
                    (ROOT / "vendor" / artifact["file"]).read_bytes()
                ).hexdigest()
                == artifact["hash"]
            )


def test_no_sibling_runtime_or_ui_source() -> None:
    for path in [
        ROOT / "Dockerfile",
        ROOT / "pyproject.toml",
        ROOT / "ui/package.json",
    ]:
        source = path.read_text()
        assert "../../" not in source
        assert "services/discovery-engine/base-screening" not in source
        assert "shared/python" not in source
    for path in (ROOT / "src").rglob("*.py"):
        assert "import base_screening" not in path.read_text()
        assert "from base_screening" not in path.read_text()
    assert not (ROOT / "ui/Dockerfile.runtime-patch").exists()


def test_only_owner_inputs_and_independent_domain_roles_in_compose() -> None:
    source = (ROOT / "compose.source.yml").read_text() + (
        ROOT / "compose.yml"
    ).read_text()
    inputs = re.findall(r"\$\{([A-Z][A-Z0-9_]*)", source)
    assert inputs and all(name.startswith("AELEV_ASC_") for name in inputs)
    assert "profiles: [runtime]" in source
    assert "consumer:" in source
    assert "worker:" in source
    assert "outbox:" in source
    assert "durable-delivery:" in source
    assert "context: ." in source


def test_ui_build_uses_the_same_owner_prefix() -> None:
    dockerfile = (ROOT / "ui/Dockerfile").read_text()
    arguments = re.findall(r"^ARG ([A-Z][A-Z0-9_]*)", dockerfile, re.MULTILINE)
    assert arguments
    assert all(name.startswith("AELEV_ASC_") for name in arguments)
    assert 'envPrefix: "AELEV_ASC_"' in (ROOT / "ui/vite.config.ts").read_text()


def test_compose_entry_selects_one_owner_recipe_and_is_packaged() -> None:
    entry = (ROOT / "compose.yml").read_text()
    assert "services:" not in entry and "volumes:" not in entry
    assert entry.count("path:") == 1
    assert "${AELEV_ASC_DEPLOYMENT_COMPOSE_FILE:-./compose.source.yml}" in entry
    dockerfile = (ROOT / "Dockerfile").read_text()
    for target in ("operator-installer", "test"):
        stage = dockerfile.split(" AS " + target + "\n", 1)[1].split("\nFROM ", 1)[0]
        assert "COPY compose.yml compose.source.yml compose.compute-local.yml" in stage


def test_env_example_covers_exactly_the_compose_inputs_without_inline_secrets() -> None:
    source = (ROOT / ".env.example").read_text()
    entries = re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", source, re.MULTILINE)
    settings = dict(entries)
    assert len(settings) == len(entries)
    assert settings and all(name.startswith("AELEV_ASC_") for name in settings)
    assert set(settings) == set(
        re.findall(
            r"\$\{([A-Z][A-Z0-9_]*)",
            (ROOT / "compose.source.yml").read_text()
            + (ROOT / "compose.yml").read_text(),
        )
    )
    assert settings["AELEV_ASC_MODE"] == "SERVICE"
    assert {name for name, value in settings.items() if not value} == {
        "AELEV_ASC_STATUS_IMAGE"
    }
    assert (
        "${AELEV_ASC_STATUS_IMAGE:-${AELEV_ASC_IMAGE:?set owner runtime image}}"
        in (ROOT / "compose.source.yml").read_text()
    )
    assert not any(
        re.search(r"(?:PASSWORD|TOKEN|CLIENT_SECRET|PRIVATE_KEY)(?:_FILE)?$", name)
        for name in settings
    )


def test_operator_documentation_has_one_working_env_file() -> None:
    for name in ("README.md", "USER_MANUAL.md", "SPEC.md"):
        source = (ROOT / name).read_text()
        assert "secrets/preview.env" not in source
        assert ".env.example" in source
    for name in (".gitignore", ".dockerignore"):
        assert ".env" in (ROOT / name).read_text().splitlines()


def test_sender_health_trust_has_its_own_two_way_bundle() -> None:
    config = json.loads((ROOT / "observability/sender.local.json").read_text())
    assert config["health_ca"].endswith("/health-ca.crt")
    assert config["health_cert"].endswith("/local-query.crt")
    assert config["client_ca"].endswith("/local-write-ca.crt")
    assert config["health_ca"] != config["client_ca"]


def test_operator_routes_have_owned_documentation() -> None:
    endpoints = (ROOT / "ENDPOINTS.md").read_text()
    for route in (
        "/overview",
        "/jobs",
        "/delivery",
        "/publication",
        "/processes",
        "/healthz",
        "/readyz",
        "/metrics",
        "/docs/init.js",
        "/openapi.json",
    ):
        assert route in endpoints
