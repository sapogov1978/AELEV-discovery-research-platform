from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

import pytest

from base_screening.contract_artifact import verify_contract_artifact

SERVICE_ROOT = Path(__file__).resolve().parents[1]


def test_backend_delivery_has_no_parent_tree_dependency() -> None:
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    pyproject = (SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert not (SERVICE_ROOT / "Dockerfile.runtime-patch").exists()
    assert not (SERVICE_ROOT / "Dockerfile.fast-runtime-patch").exists()
    assert "services/discovery-engine/base-screening" not in dockerfile
    assert "shared/python" not in dockerfile
    assert "shared/contracts" not in dockerfile
    assert "../../" not in pyproject


@pytest.mark.parametrize("name", ["aelev-service-support", "aelev-platform-ui-client"])
def test_active_sdk_wheel_matches_exact_project_and_lock_pin(name: str) -> None:
    project = tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((SERVICE_ROOT / "poetry.lock").read_text())
    packages = [package for package in lock["package"] if package["name"] == name]
    assert len(packages) == 1
    package = packages[0]
    relative = project["tool"]["poetry"]["dependencies"][name]["path"]
    wheel = Path(relative)
    assert wheel.parent == Path("vendor") and wheel.suffix == ".whl"
    assert f"{name}=={package['version']}" in project["project"]["dependencies"]
    assert package["source"] == {"type": "file", "url": relative}
    digest = hashlib.sha256((SERVICE_ROOT / wheel).read_bytes()).hexdigest()
    assert package["files"] == [{"file": wheel.name, "hash": f"sha256:{digest}"}]


def test_delivery_keeps_only_the_required_kafka_typing_stub() -> None:
    typing_files = sorted(
        path.relative_to(SERVICE_ROOT).as_posix()
        for path in (SERVICE_ROOT / "typings").rglob("*")
        if path.is_file()
    )
    assert typing_files == [
        "typings/confluent_kafka/__init__.pyi",
        "typings/confluent_kafka/admin.pyi",
    ]
    assert 'stubPath = "typings"' in (SERVICE_ROOT / "pyproject.toml").read_text(
        encoding="utf-8"
    )


def test_delivery_has_one_canonical_test_directory() -> None:
    assert not (SERVICE_ROOT / "tests").exists()
    assert (SERVICE_ROOT / "test" / "test_compose_configuration.py").is_file()
    assert (SERVICE_ROOT / "test" / "alerts.test.yml").is_file()
    pyproject = (SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'testpaths = ["test"]' in pyproject
    assert 'include = ["src", "test"]' in pyproject
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY test ./test" in dockerfile
    assert 'CMD ["python", "-m", "pytest", "test"]' in dockerfile


def test_typing_runtime_is_digest_pinned_and_only_in_the_test_image() -> None:
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    before, test_stage = dockerfile.split("FROM base AS test", 1)
    copy = "COPY --from=pyright-node /usr/local/bin/node /usr/local/bin/node"
    assert "FROM node:22.18.0-bookworm-slim@sha256:" in before
    assert copy not in before
    assert copy in test_stage
    assert "RUN node --version && pyright --version" in test_stage
    assert "libstdc++6" in test_stage


def test_status_journal_uses_pinned_compatible_sqlite_without_changing_python() -> None:
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text()
    assert "FROM python:3.13.7-slim-bookworm@sha256:" in dockerfile
    assert "sqlite-autoconf-3530400.tar.gz" in dockerfile
    assert (
        "--checksum=sha256:0e9483900e92cd5de8fd48d16bf9200145a61f7fd5be542a5ac81d8a9516eb9c"
        in dockerfile
    )
    assert (
        "67f423e9ebbbdc473cbc4772c872ee6b89f31fde4ed0279a5c25d5f65c043a16" in dockerfile
    )
    assert "COPY --from=sqlite-builder /sqlite /opt/aelev/sqlite" in dockerfile
    assert 'sqlite3.sqlite_version == "3.53.4"' in dockerfile


def test_delivery_includes_required_readiness_and_release_artifacts() -> None:
    assert (SERVICE_ROOT / "TASKS.md").is_file()
    policy = json.loads(
        (SERVICE_ROOT / "deployment" / "release-admission-policy.json").read_text(
            encoding="utf-8"
        )
    )
    assert policy["policy_id"] == "base-screening-release-v1"
    assert policy["protected_environment"] == "base-screening-production-release"


def test_network_exercise_is_service_root_self_contained() -> None:
    script = (SERVICE_ROOT / "test" / "run-kind-network-e2e.sh").read_text(
        encoding="utf-8"
    )
    assert "REPOSITORY_ROOT" not in script
    assert "services/discovery-engine/base-screening" not in script
    assert '"$SERVICE_ROOT/Dockerfile" "$SERVICE_ROOT"' in script


def test_active_delivery_has_no_link_frontier_mechanism() -> None:
    compose = (SERVICE_ROOT / "compose.yml").read_text(encoding="utf-8")
    example_environment = (SERVICE_ROOT / ".env.example").read_text(encoding="utf-8")
    source_root = SERVICE_ROOT / "src" / "base_screening"

    assert not (source_root / "link_discovery.py").exists()
    assert "FRONTIER_MAX_OBSERVED_HOSTS_PER_PAGE" not in compose
    assert "FRONTIER_MAX_DEPTH" not in compose
    assert "FRONTIER_MAX_OBSERVED_HOSTS_PER_PAGE" not in example_environment
    assert "FRONTIER_MAX_DEPTH" not in example_environment


def test_ui_delivery_has_no_parent_tree_dependency() -> None:
    ui_root = SERVICE_ROOT / "ui"
    dockerfile = (ui_root / "Dockerfile").read_text(encoding="utf-8")
    package = (ui_root / "package.json").read_text(encoding="utf-8")
    vite = (ui_root / "vite.config.ts").read_text(encoding="utf-8")
    assert not (ui_root / "Dockerfile.runtime-patch").exists()
    assert "shared/operator-ui-kit" not in dockerfile
    assert "../../../" not in package
    assert "../../../" not in vite
    assert "vendor/aelev-operator-ui-kit-0.1.4.tgz" in package


@pytest.mark.parametrize(
    ("relative", "digest"),
    [
        (
            "aelev_service_support-1.2.0-py3-none-any.whl",
            "73c7cf5da5d2499cabe1020197bd4a266aebafb63c93cf03d2e64fcbaa0636b5",
        ),
        (
            "aelev_platform_ui_client-1.1.1-py3-none-any.whl",
            "6137c8f99afcbf317f9313b4ea739490564c8fe3a68892a811d323b0e29fb61b",
        ),
    ],
)
def test_vendored_python_artifact_matches_documented_digest(
    relative: str, digest: str
) -> None:
    assert (
        hashlib.sha256((SERVICE_ROOT / "vendor" / relative).read_bytes()).hexdigest()
        == digest
    )


def test_exported_contract_artifact_is_complete_and_digest_pinned() -> None:
    verify_contract_artifact()
    manifest = json.loads(
        (SERVICE_ROOT / "contracts" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["canonical_source"] == "service-owned standalone contract snapshot"
    assert "asyncapi.json" in manifest["files"]
    assert manifest["events"] == [
        "DiscoveryStageCommand",
        "DomainDelegationDeltaBatch",
        "DomainDelegationLifecycleChanged",
        "DomainDelegationSnapshot",
        "PolicyPublishedV3",
        "PolicyLocalizationRequestedV3",
        "PolicyLocalizationProvidedV3",
        "PolicyPublishedV4",
        "PolicyLocalizationRequestedV4",
        "PolicyLocalizationProvidedV4",
        "DiscoveryDeliveryRecorded",
        "DiscoveryDeliveryAcknowledged",
        "DiscoveryDeliveryReplayRequested",
    ]
    artifact = json.loads(
        (SERVICE_ROOT / "contracts" / "asyncapi.json").read_text(encoding="utf-8")
    )
    assert set(artifact["components"]["messages"]) == set(manifest["events"])
