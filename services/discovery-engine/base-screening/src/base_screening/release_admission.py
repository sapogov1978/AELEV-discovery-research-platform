"""Create auditable release-admission decisions from immutable evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import cast

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}$")


class ReleaseAdmissionError(RuntimeError):
    """Raised when release evidence is incomplete or violates policy."""


def _json_object(path: Path) -> dict[str, object]:
    try:
        value = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseAdmissionError(f"INVALID_JSON:{path.name}") from error
    if not isinstance(value, dict):
        raise ReleaseAdmissionError(f"INVALID_JSON_OBJECT:{path.name}")
    return cast(dict[str, object], value)


def _digest_bytes(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _digest_file(path: Path) -> str:
    try:
        return _digest_bytes(path.read_bytes())
    except OSError as error:
        raise ReleaseAdmissionError(f"EVIDENCE_NOT_READABLE:{path.name}") from error


def _canonical_digest(value: dict[str, object]) -> str:
    return _digest_bytes(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )


def _version_tuple(value: str) -> tuple[int, ...]:
    if not _VERSION.fullmatch(value):
        raise ReleaseAdmissionError("SCANNER_VERSION_INVALID")
    return tuple(int(part) for part in value.split("."))


def _string_list(value: object, *, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ReleaseAdmissionError(f"POLICY_FIELD_INVALID:{field}")
    items = cast(list[object], value)
    if any(not isinstance(item, str) for item in items):
        raise ReleaseAdmissionError(f"POLICY_FIELD_INVALID:{field}")
    result = tuple(cast(list[str], items))
    if not result or len(result) != len(set(result)):
        raise ReleaseAdmissionError(f"POLICY_FIELD_INVALID:{field}")
    return result


def evaluate_release(
    *,
    policy_path: Path,
    report_path: Path,
    sbom_path: Path,
    provenance_path: Path,
    image_name: str,
    image_digest: str,
    platform: str,
    scanner_version: str,
) -> dict[str, object]:
    """Evaluate one exact image without hiding unfixed findings."""
    policy = _json_object(policy_path)
    report = _json_object(report_path)
    if policy.get("schema_version") != "1.0.0":
        raise ReleaseAdmissionError("POLICY_SCHEMA_UNSUPPORTED")
    policy_id = policy.get("policy_id")
    protected_environment = policy.get("protected_environment")
    minimum_scanner_version = policy.get("minimum_scanner_version")
    if (
        not isinstance(policy_id, str)
        or not policy_id
        or not isinstance(protected_environment, str)
        or not protected_environment
        or not isinstance(minimum_scanner_version, str)
    ):
        raise ReleaseAdmissionError("POLICY_FIELDS_INVALID")
    severities = set(
        _string_list(policy.get("blocking_severities"), field="blocking_severities")
    )
    platforms = set(_string_list(policy.get("platforms"), field="platforms"))
    if platform not in platforms:
        raise ReleaseAdmissionError("PLATFORM_NOT_ADMITTED")
    if _version_tuple(scanner_version) < _version_tuple(minimum_scanner_version):
        raise ReleaseAdmissionError("SCANNER_VERSION_TOO_OLD")
    if not image_name.startswith("ghcr.io/") or "@" in image_name or ":" in image_name:
        raise ReleaseAdmissionError("IMAGE_NAME_INVALID")
    if not _DIGEST.fullmatch(image_digest):
        raise ReleaseAdmissionError("IMAGE_DIGEST_INVALID")
    if report.get("SchemaVersion") != 2 or not isinstance(report.get("Results"), list):
        raise ReleaseAdmissionError("TRIVY_REPORT_INVALID")
    findings: dict[tuple[str, str, str, str], dict[str, str]] = {}
    for raw_result in cast(list[object], report["Results"]):
        if not isinstance(raw_result, dict):
            raise ReleaseAdmissionError("TRIVY_REPORT_INVALID")
        result = cast(dict[str, object], raw_result)
        target = result.get("Target")
        vulnerabilities = result.get("Vulnerabilities", [])
        if not isinstance(target, str) or not isinstance(vulnerabilities, list):
            raise ReleaseAdmissionError("TRIVY_REPORT_INVALID")
        for raw_vulnerability in cast(list[object], vulnerabilities):
            if not isinstance(raw_vulnerability, dict):
                raise ReleaseAdmissionError("TRIVY_REPORT_INVALID")
            vulnerability = cast(dict[str, object], raw_vulnerability)
            severity = vulnerability.get("Severity")
            if severity not in severities:
                continue
            vulnerability_id = vulnerability.get("VulnerabilityID")
            package = vulnerability.get("PkgName")
            installed = vulnerability.get("InstalledVersion")
            fixed = vulnerability.get("FixedVersion")
            if (
                not isinstance(vulnerability_id, str)
                or not vulnerability_id
                or not isinstance(package, str)
                or not package
                or not isinstance(installed, str)
                or not isinstance(fixed, str)
                or not isinstance(severity, str)
            ):
                raise ReleaseAdmissionError("TRIVY_FINDING_INVALID")
            key = (vulnerability_id, package, installed, target)
            findings[key] = {
                "id": vulnerability_id,
                "package": package,
                "installed_version": installed,
                "fixed_version": fixed,
                "severity": severity,
                "target": target,
            }
    ordered = tuple(findings[key] for key in sorted(findings))
    fixable = [finding for finding in ordered if finding["fixed_version"].strip()]
    unfixed = [finding for finding in ordered if not finding["fixed_version"].strip()]
    state = "BLOCKED" if fixable else "REVIEW_REQUIRED" if unfixed else "PASSED"
    return {
        "schema_version": "1.0.0",
        "policy_id": policy_id,
        "policy_digest": _canonical_digest(policy),
        "state": state,
        "image_name": image_name,
        "image_digest": image_digest,
        "platform": platform,
        "scanner": {"name": "trivy", "version": scanner_version},
        "report_digest": _digest_file(report_path),
        "sbom_digest": _digest_file(sbom_path),
        "provenance_digest": _digest_file(provenance_path),
        "protected_environment": protected_environment,
        "summary": {
            "blocking_with_compatible_fix": len(fixable),
            "unfixed_requiring_review": len(unfixed),
        },
        "blocking_findings": fixable,
        "review_findings": unfixed,
    }


def build_provenance(
    *,
    image_name: str,
    image_digest: str,
    repository: str,
    commit_sha: str,
    source_ref: str,
    workflow_ref: str,
    run_id: str,
    target: str,
    platform: str,
) -> dict[str, object]:
    """Create the exact SLSA v1 predicate for protected admission."""
    if (
        not image_name.startswith("ghcr.io/")
        or "@" in image_name
        or ":" in image_name
        or not _DIGEST.fullmatch(image_digest)
        or not re.fullmatch(r"[0-9a-f]{40}", commit_sha)
        or not repository
        or not source_ref.startswith("refs/")
        or not workflow_ref
        or not run_id
        or not target
        or not platform.startswith("linux/")
    ):
        raise ReleaseAdmissionError("PROVENANCE_CONTEXT_INVALID")
    return {
        "buildDefinition": {
            "buildType": "https://aelev.invalid/buildtypes/docker-buildx/v1",
            "externalParameters": {
                "image_name": image_name,
                "image_digest": image_digest,
                "target": target,
                "platform": platform,
                "source_ref": source_ref,
            },
            "internalParameters": {
                "repository": repository,
                "workflow_ref": workflow_ref,
            },
            "resolvedDependencies": [
                {
                    "uri": f"git+https://github.com/{repository}@{source_ref}",
                    "digest": {"gitCommit": commit_sha},
                }
            ],
        },
        "runDetails": {
            "builder": {"id": workflow_ref},
            "metadata": {
                "invocationId": f"https://github.com/{repository}/actions/runs/{run_id}"
            },
        },
    }


def finalize_release(
    decision: dict[str, object],
    *,
    environment: str,
    repository: str,
    workflow_ref: str,
    run_id: str,
) -> dict[str, object]:
    """Bind a non-blocked decision to the protected admission job."""
    state = decision.get("state")
    expected_environment = decision.get("protected_environment")
    image_name = decision.get("image_name")
    image_digest = decision.get("image_digest")
    if state not in {"PASSED", "REVIEW_REQUIRED"}:
        raise ReleaseAdmissionError("RELEASE_DECISION_BLOCKED")
    if not isinstance(expected_environment, str) or environment != expected_environment:
        raise ReleaseAdmissionError("PROTECTED_ENVIRONMENT_MISMATCH")
    if (
        not isinstance(image_name, str)
        or not isinstance(image_digest, str)
        or not _DIGEST.fullmatch(image_digest)
        or not repository
        or not workflow_ref
        or not run_id
    ):
        raise ReleaseAdmissionError("FINAL_ADMISSION_CONTEXT_INVALID")
    return {
        "schema_version": "1.0.0",
        "predicate_type": "https://aelev.invalid/attestations/release-admission/v1",
        "state": "ADMITTED",
        "preliminary_state": state,
        "preliminary_decision_digest": _canonical_digest(decision),
        "image_name": image_name,
        "image_digest": image_digest,
        "environment": environment,
        "repository": repository,
        "workflow_ref": workflow_ref,
        "run_id": run_id,
    }


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--policy", type=Path, required=True)
    evaluate.add_argument("--report", type=Path, required=True)
    evaluate.add_argument("--sbom", type=Path, required=True)
    evaluate.add_argument("--provenance", type=Path, required=True)
    evaluate.add_argument("--image-name", required=True)
    evaluate.add_argument("--image-digest", required=True)
    evaluate.add_argument("--platform", required=True)
    evaluate.add_argument("--scanner-version", required=True)
    evaluate.add_argument("--output", type=Path, required=True)
    provenance = commands.add_parser("provenance")
    provenance.add_argument("--image-name", required=True)
    provenance.add_argument("--image-digest", required=True)
    provenance.add_argument("--repository", required=True)
    provenance.add_argument("--commit-sha", required=True)
    provenance.add_argument("--source-ref", required=True)
    provenance.add_argument("--workflow-ref", required=True)
    provenance.add_argument("--run-id", required=True)
    provenance.add_argument("--target", required=True)
    provenance.add_argument("--platform", required=True)
    provenance.add_argument("--output", type=Path, required=True)
    finalize = commands.add_parser("finalize")
    finalize.add_argument("--decision", type=Path, required=True)
    finalize.add_argument("--environment", required=True)
    finalize.add_argument("--repository", required=True)
    finalize.add_argument("--workflow-ref", required=True)
    finalize.add_argument("--run-id", required=True)
    finalize.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    if arguments.command == "evaluate":
        decision = evaluate_release(
            policy_path=arguments.policy,
            report_path=arguments.report,
            sbom_path=arguments.sbom,
            provenance_path=arguments.provenance,
            image_name=arguments.image_name,
            image_digest=arguments.image_digest,
            platform=arguments.platform,
            scanner_version=arguments.scanner_version,
        )
        _write_json(arguments.output, decision)
        if decision["state"] == "BLOCKED":
            raise SystemExit(2)
        return
    if arguments.command == "provenance":
        predicate = build_provenance(
            image_name=arguments.image_name,
            image_digest=arguments.image_digest,
            repository=arguments.repository,
            commit_sha=arguments.commit_sha,
            source_ref=arguments.source_ref,
            workflow_ref=arguments.workflow_ref,
            run_id=arguments.run_id,
            target=arguments.target,
            platform=arguments.platform,
        )
        _write_json(arguments.output, predicate)
        return
    final = finalize_release(
        _json_object(arguments.decision),
        environment=arguments.environment,
        repository=arguments.repository,
        workflow_ref=arguments.workflow_ref,
        run_id=arguments.run_id,
    )
    _write_json(arguments.output, final)


if __name__ == "__main__":
    main()
