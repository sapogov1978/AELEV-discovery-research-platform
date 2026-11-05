#!/usr/bin/env python3
"""Validate the required Mermaid architecture surface and local click targets."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SERVICE_DIAGRAMS = (
    "services/infrastructure/spire/architecture.mmd",
    "services/infrastructure/public-egress-gateway/architecture.mmd",
    "services/infrastructure/kafka/architecture.mmd",
    "services/infrastructure/translator-service/architecture.mmd",
    "services/infrastructure/postgresql/architecture.mmd",
    "services/infrastructure/minio/architecture.mmd",
    "services/infrastructure/keycloak/architecture.mmd",
    "services/infrastructure/platform-ui/architecture.mmd",
    "services/infrastructure/observability/delivery/architecture.mmd",
    "services/infrastructure/observability/otel-collector/architecture.mmd",
    "services/infrastructure/observability/prometheus/architecture.mmd",
    "services/infrastructure/observability/blackbox-exporter/architecture.mmd",
    "services/infrastructure/observability/loki/architecture.mmd",
    "services/infrastructure/observability/tempo/architecture.mmd",
    "services/infrastructure/observability/grafana/architecture.mmd",
    "services/research-management/policy-management/architecture.mmd",
    "services/research-management/discovery-scope/architecture.mmd",
    "services/discovery-engine/zone-ingestion/architecture.mmd",
    "services/discovery-engine/base-screening/architecture.mmd",
    "services/discovery-engine/advance-screening/architecture.mmd",
    "services/discovery-engine/deep-screening/architecture.mmd",
)

COMPOSITION_DIAGRAMS = (
    "services/infrastructure/infrastructure.mmd",
    "services/infrastructure/observability/observability.mmd",
    "services/research-management/research-management.mmd",
    "services/discovery-engine/discovery-engine.mmd",
)

ARCHITECTURE_DIAGRAMS = (
    "docs/architecture/diagrams/repositories.mmd",
    "docs/architecture/diagrams/system-context.mmd",
    "docs/architecture/diagrams/architecture.mmd",
    "docs/architecture/diagrams/infrastructure-orchestration.mmd",
    "docs/architecture/diagrams/infrastructure-observability.mmd",
    "docs/architecture/diagrams/storage-ownership.mmd",
    "docs/architecture/diagrams/security-trust-boundaries.mmd",
    "docs/architecture/diagrams/platform-ui-flow.mmd",
    "docs/architecture/diagrams/recovery-handoff.mmd",
    "docs/architecture/diagrams/model-lifecycle.mmd",
)

HEADER = re.compile(r"^(?:flowchart|sequenceDiagram|stateDiagram-v2|classDiagram|erDiagram)\b")
CLICK = re.compile(r'^\s*click\s+\S+\s+"([^"]+)"', re.MULTILINE)


def main() -> int:
    errors: list[str] = []
    expected = SERVICE_DIAGRAMS + COMPOSITION_DIAGRAMS + ARCHITECTURE_DIAGRAMS
    for relative in expected:
        path = ROOT / relative
        if not path.is_file():
            errors.append(f"missing required diagram: {relative}")
            continue
        source = path.read_text(encoding="utf-8")
        first = next((line.strip() for line in source.splitlines() if line.strip()), "")
        if not HEADER.match(first):
            errors.append(f"invalid Mermaid header: {relative}: {first!r}")
        if "<<<<<<<" in source or ">>>>>>>" in source:
            errors.append(f"conflict marker in diagram: {relative}")
        if "Connector Builder" in source or "Connector Review" in source:
            errors.append(f"out-of-scope owner in active diagram: {relative}")
        for target in CLICK.findall(source):
            if "://" in target or target.startswith("#"):
                continue
            resolved = (path.parent / target).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                errors.append(f"click target escapes repository: {relative} -> {target}")
                continue
            if not resolved.is_file():
                errors.append(f"broken click target: {relative} -> {target}")

    for relative in COMPOSITION_DIAGRAMS:
        path = ROOT / relative
        if path.is_file() and not CLICK.search(path.read_text(encoding="utf-8")):
            errors.append(f"composition has no clickable owner links: {relative}")

    if errors:
        print("Mermaid architecture validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(
        "Mermaid architecture validation passed: "
        f"{len(SERVICE_DIAGRAMS)} service, {len(COMPOSITION_DIAGRAMS)} composition, "
        f"{len(ARCHITECTURE_DIAGRAMS)} architecture diagrams."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
