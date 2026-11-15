#!/usr/bin/env python3
"""Validate ADR identity, concrete links, contract depth, and traceability paths."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


LINK = re.compile(r"\[([^]]+)]\(([^)]+)\)")
ADR_LABEL = re.compile(r"ADR-(\d{4})")
STATUS = re.compile(r"^- \*\*Статус:\*\*\s*(.+)$", re.MULTILINE)
MINIMUM_CONCRETE_SERVICE_ADRS = 30

MINIMUM_CONTRACT_LINES = {
    "base-screening-admin.md": 50,
    "discovery-cascade.md": 90,
    "discovery-delivery.md": 70,
    "grpc.md": 15,
    "health-readiness.md": 20,
    "internal-events.md": 80,
    "model-compute.md": 45,
    "platform-ui-injection.md": 75,
    "platform-ui-modules.md": 20,
    "policy-management.md": 60,
    "telemetry.md": 40,
    "translation.md": 60,
    "workload-identity.md": 40,
    "zone-ingestion-admin.md": 70,
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    errors: list[str] = []
    lineage_path = root / "docs/audit/adr-lineage.json"
    traceability_path = root / "docs/audit/traceability.json"
    try:
        lineage = json.loads(lineage_path.read_text(encoding="utf-8"))
        traceability = json.loads(traceability_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"Architecture audit metadata is unreadable: {error}")
        return 1

    entries = lineage.get("entries")
    if not isinstance(entries, list):
        print("adr-lineage.json entries must be a list")
        return 1
    by_path: dict[str, dict[str, object]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            fail(errors, "invalid ADR lineage entry")
            continue
        relative = str(entry["path"])
        if relative in by_path:
            fail(errors, f"duplicate ADR lineage path: {relative}")
            continue
        by_path[relative] = entry
        path = root / relative
        if not path.is_file():
            fail(errors, f"missing ADR file: {relative}")
            continue
        text = path.read_text(encoding="utf-8")
        if entry.get("standalone_sha256") != digest(path):
            fail(errors, f"stale ADR standalone hash: {relative}")
        if not STATUS.search(text):
            fail(errors, f"ADR status missing: {relative}")
        kind = entry.get("kind")
        if kind in {"direct", "lineage"}:
            source_path = entry.get("source_path")
            source_hash = entry.get("source_sha256")
            if not isinstance(source_path, str) or not source_path.startswith(
                "docs/adr/"
            ):
                fail(errors, f"source path missing: {relative}")
            if not isinstance(source_hash, str) or not re.fullmatch(
                r"[0-9a-f]{64}", source_hash
            ):
                fail(errors, f"source hash missing: {relative}")

    actual_adrs = {
        path.relative_to(root).as_posix()
        for path in (root / "docs/adr").rglob("*.md")
        if path.name not in {"INDEX.md", "CANONICAL.md"}
    }
    if actual_adrs != set(by_path):
        for path in sorted(actual_adrs - set(by_path)):
            fail(errors, f"ADR absent from lineage: {path}")
        for path in sorted(set(by_path) - actual_adrs):
            fail(errors, f"lineage references absent ADR: {path}")
    if len(actual_adrs) < 150:
        fail(errors, f"ADR lineage unexpectedly collapsed: {len(actual_adrs)}")

    concrete_service_adrs: set[str] = set()
    infrastructure_dependency = root / "services/infrastructure"
    for document in sorted((root / "services").rglob("*.md")):
        if document.is_relative_to(infrastructure_dependency):
            continue  # External provider ADR lineage is validated in its repository.
        text = document.read_text(encoding="utf-8")
        for label, href in LINK.findall(text):
            if not ADR_LABEL.search(label):
                continue
            if href.split("#", 1)[0].endswith("docs/adr/INDEX.md"):
                fail(errors, f"generic ADR index link: {document.relative_to(root)}")
                continue
            if href.startswith(("https://", "http://")):
                parts = urlsplit(href).path.split("/")
                if (
                    urlsplit(href).netloc != "github.com"
                    or len(parts) < 8
                    or parts[1] != "sapogov1978"
                    or parts[2].lower()
                    not in {
                        "aelev-platform-infrastructure",
                        "aelev-discovery-research-platform",
                        "platform-infrastructure",
                        "discovery-research-platform",
                        "aelev",
                    }
                    or parts[3] != "blob"
                    or not re.fullmatch(r"[0-9a-f]{40}", parts[4])
                    or parts[5:7] != ["docs", "adr"]
                    or ".." in parts
                ):
                    fail(
                        errors,
                        f"unversioned or unknown ADR reference: {document.relative_to(root)} -> {href}",
                    )
                    continue
                target = root / "/".join(parts[5:])
            else:
                target = (document.parent / href.split("#", 1)[0]).resolve()
            if not target.is_file():
                fail(
                    errors,
                    f"missing concrete ADR target: {document.relative_to(root)} -> {href}",
                )
                continue
            dependency_adrs = root / "services/infrastructure/docs/adr"
            if target.is_relative_to(dependency_adrs):
                relative = "docs/adr/" + target.relative_to(dependency_adrs).as_posix()
            else:
                relative = target.relative_to(root).as_posix()
            concrete_service_adrs.add(relative)
            if relative not in by_path:
                fail(errors, f"service ADR absent from lineage: {relative}")
    if len(concrete_service_adrs) < MINIMUM_CONCRETE_SERVICE_ADRS:
        fail(
            errors,
            f"too few concrete service ADR targets: {len(concrete_service_adrs)}",
        )

    api_root = root / "docs/api"
    for name, minimum in MINIMUM_CONTRACT_LINES.items():
        path = api_root / name
        if not path.is_file():
            fail(errors, f"normative contract missing: docs/api/{name}")
            continue
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines < minimum:
            fail(
                errors,
                f"normative contract collapsed: docs/api/{name} has {lines} lines, expected at least {minimum}",
            )

    trace_entries = traceability.get("entries")
    if not isinstance(trace_entries, list) or len(trace_entries) < 10:
        fail(errors, "traceability must contain at least ten behavior chains")
    else:
        seen_ids: set[str] = set()
        for entry in trace_entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                fail(errors, "invalid traceability entry")
                continue
            entry_id = str(entry["id"])
            if entry_id in seen_ids:
                fail(errors, f"duplicate traceability id: {entry_id}")
            seen_ids.add(entry_id)
            for field in ("behavior", "owner"):
                if (
                    not isinstance(entry.get(field), str)
                    or not str(entry[field]).strip()
                ):
                    fail(errors, f"traceability {entry_id} lacks {field}")
            for field in ("adrs", "contracts", "artifacts", "tests"):
                values = entry.get(field)
                if not isinstance(values, list) or not values:
                    fail(errors, f"traceability {entry_id} lacks {field}")
                    continue
                for value in values:
                    if not isinstance(value, str) or not (root / value).exists():
                        fail(
                            errors,
                            f"traceability {entry_id} missing {field} path: {value}",
                        )
                    if field == "adrs" and value not in by_path:
                        fail(
                            errors,
                            f"traceability {entry_id} ADR absent from lineage: {value}",
                        )

    if errors:
        print("Architecture traceability validation failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1
    print(
        f"Architecture traceability passed: {len(actual_adrs)} ADRs, "
        f"{len(concrete_service_adrs)} concrete service ADR targets, "
        f"{len(MINIMUM_CONTRACT_LINES)} normative contracts, "
        f"{len(trace_entries)} behavior chains"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
