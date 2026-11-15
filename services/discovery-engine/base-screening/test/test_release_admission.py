from __future__ import annotations

import json
from pathlib import Path

import pytest

from base_screening.release_admission import (
    ReleaseAdmissionError,
    build_provenance,
    evaluate_release,
    finalize_release,
)


def _write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _policy(tmp_path: Path) -> Path:
    return _write(
        tmp_path / "policy.json",
        {
            "schema_version": "1.0.0",
            "policy_id": "base-screening-release-v1",
            "minimum_scanner_version": "0.74.0",
            "blocking_severities": ["HIGH", "CRITICAL"],
            "platforms": ["linux/arm64"],
            "protected_environment": "base-screening-production-release",
        },
    )


def _report(tmp_path: Path, *, fixed_version: str) -> Path:
    return _write(
        tmp_path / "trivy.json",
        {
            "SchemaVersion": 2,
            "Results": [
                {
                    "Target": "Debian 12",
                    "Vulnerabilities": [
                        {
                            "VulnerabilityID": "CVE-2099-0001",
                            "PkgName": "example",
                            "InstalledVersion": "1.0",
                            "FixedVersion": fixed_version,
                            "Severity": "HIGH",
                        }
                    ],
                }
            ],
        },
    )


def _evaluate(tmp_path: Path, *, fixed_version: str) -> dict[str, object]:
    sbom = _write(tmp_path / "sbom.json", {})
    provenance = _write(tmp_path / "provenance.json", {})
    return evaluate_release(
        policy_path=_policy(tmp_path),
        report_path=_report(tmp_path, fixed_version=fixed_version),
        sbom_path=sbom,
        provenance_path=provenance,
        image_name="ghcr.io/sapogov1978/AELEV-discovery-research-platform-base-screening",
        image_digest="sha256:" + "1" * 64,
        platform="linux/arm64",
        scanner_version="0.74.0",
    )


def test_compatible_fix_blocks_release(tmp_path: Path) -> None:
    decision = _evaluate(tmp_path, fixed_version="1.1")
    assert decision["state"] == "BLOCKED"


def test_unfixed_finding_requires_protected_review(tmp_path: Path) -> None:
    decision = _evaluate(tmp_path, fixed_version="")
    assert decision["state"] == "REVIEW_REQUIRED"
    final = finalize_release(
        decision,
        environment="base-screening-production-release",
        repository="sapogov1978/AELEV-discovery-research-platform",
        workflow_ref=(
            "sapogov1978/AELEV-discovery-research-platform/.github/workflows/"
            "base-screening-release.yml@refs/tags/base-screening-v1.0.0"
        ),
        run_id="123",
    )
    assert final["state"] == "ADMITTED"
    assert final["preliminary_state"] == "REVIEW_REQUIRED"


def test_review_cannot_bypass_protected_environment(tmp_path: Path) -> None:
    decision = _evaluate(tmp_path, fixed_version="")
    with pytest.raises(ReleaseAdmissionError, match="PROTECTED_ENVIRONMENT_MISMATCH"):
        finalize_release(
            decision,
            environment="unprotected",
            repository="sapogov1978/AELEV-discovery-research-platform",
            workflow_ref="workflow-ref",
            run_id="123",
        )


def test_scanner_and_platform_are_pinned(tmp_path: Path) -> None:
    sbom = _write(tmp_path / "sbom.json", {})
    provenance = _write(tmp_path / "provenance.json", {})
    policy = _policy(tmp_path)
    report = _report(tmp_path, fixed_version="")
    with pytest.raises(ReleaseAdmissionError, match="SCANNER_VERSION_TOO_OLD"):
        evaluate_release(
            policy_path=policy,
            report_path=report,
            sbom_path=sbom,
            provenance_path=provenance,
            image_name="ghcr.io/sapogov1978/AELEV-discovery-research-platform-base-screening",
            image_digest="sha256:" + "1" * 64,
            platform="linux/arm64",
            scanner_version="0.73.0",
        )
    with pytest.raises(ReleaseAdmissionError, match="PLATFORM_NOT_ADMITTED"):
        evaluate_release(
            policy_path=policy,
            report_path=report,
            sbom_path=sbom,
            provenance_path=provenance,
            image_name="ghcr.io/sapogov1978/AELEV-discovery-research-platform-base-screening",
            image_digest="sha256:" + "1" * 64,
            platform="linux/amd64",
            scanner_version="0.74.0",
        )


def test_provenance_binds_exact_source_build_and_digest() -> None:
    predicate = build_provenance(
        image_name="ghcr.io/sapogov1978/AELEV-discovery-research-platform-base-screening",
        image_digest="sha256:" + "1" * 64,
        repository="sapogov1978/AELEV-discovery-research-platform",
        commit_sha="2" * 40,
        source_ref="refs/tags/base-screening-v1.0.0",
        workflow_ref=(
            "sapogov1978/AELEV-discovery-research-platform/.github/workflows/"
            "base-screening-release.yml@refs/tags/base-screening-v1.0.0"
        ),
        run_id="123",
        target="runtime",
        platform="linux/arm64",
    )
    definition = predicate["buildDefinition"]
    assert isinstance(definition, dict)
    assert definition["resolvedDependencies"] == [
        {
            "uri": (
                "git+https://github.com/sapogov1978/AELEV-discovery-research-platform@"
                "refs/tags/base-screening-v1.0.0"
            ),
            "digest": {"gitCommit": "2" * 40},
        }
    ]
