"""Static evidence for ADR-0082 service-tree-only delivery."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from zone_ingestion.contract_artifact import verify_contract_artifact

SERVICE_ROOT = Path(__file__).resolve().parents[1]


def test_backend_delivery_has_no_parent_tree_dependency() -> None:
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    pyproject = (SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert not (SERVICE_ROOT / "Dockerfile.runtime-patch").exists()
    assert "services/discovery-engine/zone-ingestion" not in dockerfile
    assert "shared/python" not in dockerfile
    assert "shared/contracts" not in dockerfile
    assert "../../" not in pyproject
    assert "aelev_service_support-1.0.0-py3-none-any.whl" in pyproject


def test_ui_delivery_has_no_parent_tree_dependency() -> None:
    ui_root = SERVICE_ROOT / "ui"
    dockerfile = (ui_root / "Dockerfile").read_text(encoding="utf-8")
    runtime_patch = (ui_root / "Dockerfile.runtime-patch").read_text(encoding="utf-8")
    package = (ui_root / "package.json").read_text(encoding="utf-8")
    vite = (ui_root / "vite.config.ts").read_text(encoding="utf-8")
    assert "shared/operator-ui-kit" not in dockerfile
    assert "services/discovery-engine/zone-ingestion" not in runtime_patch
    assert "shared/" not in runtime_patch
    assert "../../../" not in package
    assert "../../../" not in vite
    assert "vendor/aelev-operator-ui-kit-0.1.4.tgz" in package


def test_vendored_support_artifact_matches_documented_digest() -> None:
    wheel = SERVICE_ROOT / "vendor" / "aelev_service_support-1.0.0-py3-none-any.whl"
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == (
        "80e9f6f8f5a4a937de187ee355d293d5fa1543ee55d3db8715f246465987511c"
    )


def test_exported_contract_artifact_is_complete_and_digest_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract_root = SERVICE_ROOT / "contracts"
    monkeypatch.setenv("AELEV_ZIS_CONTRACT_ROOT", str(contract_root))
    verify_contract_artifact()
    manifest = json.loads((contract_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["canonical_source"] == "service-owned standalone contract snapshot"
    assert "asyncapi.json" in manifest["files"]
