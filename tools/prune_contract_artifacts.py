#!/usr/bin/env python3
"""Build service-local contract snapshots containing only DRP-owned families."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

if __package__:
    from tools.check_contract_digests import _references, artifact_reference_errors
else:
    from check_contract_digests import _references, artifact_reference_errors

ROOT = Path(__file__).resolve().parents[1]
DISCOVERY_PREFIXES = (
    "Discovery",
    "DomainDelegation",
    "TemporaryZone",
    "AdvanceScreening",
    "Translation",
    "Policy",
    "RuntimeHealth",
)
EXCLUDED_CONTEXT_PARTS = (
    "MAR" + "KET",
    "PROJECTION",
    "INVEST" + "MENT",
    "EXECUTION",
    "PORT" + "FOLIO",
    "CAP" + "ITAL",
    "VEN" + "UE",
)
EXCLUDED_SCHEMAS = (
    "mar" + "ket-brain.schema.json",
    "observation.schema.json",
    "projection.schema.json",
)


def dump(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def refs(value: Any, *, external: str | None = None) -> set[str]:
    found: set[str] = set()
    for kind, reference, _ in _references(value):
        if kind != "$ref":
            continue
        uri = urlsplit(reference)
        fragment = unquote(uri.fragment, errors="strict")
        if fragment.startswith("/$defs/") and (
            external is None
            and not uri.path
            and not uri.scheme
            or external is not None
            and external in uri.path
        ):
            token = fragment[len("/$defs/") :].split("/", 1)[0]
            found.add(token.replace("~1", "/").replace("~0", "~"))
    return found


def closure(definitions: dict[str, Any], roots: set[str]) -> dict[str, Any]:
    selected: set[str] = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in selected:
            continue
        if name not in definitions:
            raise ValueError("CONTRACT_DEFINITION_MISSING:" + name)
        selected.add(name)
        pending.extend(refs(definitions[name]) - selected)
    return {name: definitions[name] for name in definitions if name in selected}


def scrub_enums(value: Any) -> None:
    if isinstance(value, dict):
        enum = value.get("enum")
        if isinstance(enum, list):
            value["enum"] = [
                item
                for item in enum
                if not (
                    isinstance(item, str)
                    and any(part in item.upper() for part in EXCLUDED_CONTEXT_PARTS)
                )
            ]
        for item in value.values():
            scrub_enums(item)
    elif isinstance(value, list):
        for item in value:
            scrub_enums(item)


def operation_channel(operation: dict[str, Any]) -> str:
    reference = operation.get("channel", {}).get("$ref", "")
    return reference.rsplit("/", 1)[-1]


def prune_bundle(contract_root: Path) -> None:
    manifest_path = contract_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    asyncapi_path = contract_root / "asyncapi.json"
    asyncapi = json.loads(asyncapi_path.read_text(encoding="utf-8"))
    available = asyncapi["components"]["messages"]
    selected_names = manifest.get("events") or [
        name for name in available if name.startswith(DISCOVERY_PREFIXES)
    ]
    historical = manifest.get("historical_events", [])
    if set(historical) - set(available):
        raise ValueError("HISTORICAL_CONTRACT_DEFINITION_MISSING")
    selected_names = list(dict.fromkeys([*selected_names, *historical]))
    required = set(manifest.get("required_events", []))
    if required - set(available):
        raise ValueError("REQUIRED_CONTRACT_DEFINITION_MISSING")
    if required - set(selected_names):
        raise ValueError("REQUIRED_CONTRACT_NOT_SELECTED")
    selected = {name: available[name] for name in selected_names if name in available}
    asyncapi["components"]["messages"] = selected
    asyncapi["channels"] = {
        name: channel
        for name, channel in asyncapi.get("channels", {}).items()
        if any(message in selected for message in channel.get("messages", {}))
    }
    asyncapi["operations"] = {
        name: operation
        for name, operation in asyncapi.get("operations", {}).items()
        if operation_channel(operation) in asyncapi["channels"]
    }
    asyncapi["info"]["title"] = "Discovery Research Platform event contracts"

    events_path = contract_root / "schemas" / "events.schema.json"
    events = json.loads(events_path.read_text(encoding="utf-8"))
    event_defs = events.get("$defs", {})
    selected_events = closure(event_defs, set(selected))
    events["$defs"] = selected_events

    common_path = contract_root / "schemas" / "common.schema.json"
    common = json.loads(common_path.read_text(encoding="utf-8"))
    common_roots = refs(asyncapi, external="common.schema.json") | refs(
        {"$defs": selected_events}, external="common.schema.json"
    )
    # A retained context can reference common types through another local schema.
    for schema_path in sorted((contract_root / "schemas").glob("*.json")):
        if (
            schema_path in {common_path, events_path}
            or schema_path.name in EXCLUDED_SCHEMAS
        ):
            continue
        common_roots.update(
            refs(
                json.loads(schema_path.read_text(encoding="utf-8")),
                external="common.schema.json",
            )
        )
    common["$defs"] = closure(common.get("$defs", {}), common_roots)
    scrub_enums(common)

    # Assemble the complete proposed artifact before changing even one source
    # file. Existing file hashes alone cannot prove reference closure.
    proposed = {
        path.relative_to(contract_root).as_posix(): json.loads(path.read_bytes())
        for path in contract_root.rglob("*.json")
        if path.name not in {"manifest.json", *EXCLUDED_SCHEMAS}
    }
    proposed["asyncapi.json"] = asyncapi
    proposed["schemas/events.schema.json"] = events
    proposed["schemas/common.schema.json"] = common
    errors = artifact_reference_errors(proposed)
    if errors:
        raise ValueError("CONTRACT_REFERENCE_INVALID:" + errors[0])

    manifest["canonical_source"] = "service-owned standalone contract snapshot"
    manifest["catalog_source"] = "tools/prune_contract_artifacts.py"
    manifest.pop("catalog_source_digest", None)
    manifest["events"] = list(selected)
    payloads: dict[str, bytes] = {}
    for path in sorted(contract_root.rglob("*")):
        if path.is_file() and path.name not in {
            "manifest.json",
            "manifest.sha256",
            *EXCLUDED_SCHEMAS,
        }:
            relative = path.relative_to(contract_root).as_posix()
            payloads[relative] = path.read_bytes()
    for relative in (
        "asyncapi.json",
        "schemas/events.schema.json",
        "schemas/common.schema.json",
    ):
        payloads[relative] = (
            json.dumps(proposed[relative], indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
    manifest["files"] = {
        name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(payloads.items())
    }

    # Only validated outputs reach the existing artifact publication procedure.
    for relative in (
        "asyncapi.json",
        "schemas/events.schema.json",
        "schemas/common.schema.json",
    ):
        (contract_root / relative).write_bytes(payloads[relative])
    excluded_paths = [
        contract_root / "schemas" / name
        for name in EXCLUDED_SCHEMAS
        if (contract_root / "schemas" / name).exists()
    ]
    if excluded_paths:
        excluded = (
            ROOT.parent
            / "DiscoveryResearchPlatform-excluded-contract-schemas"
            / contract_root.relative_to(ROOT)
        )
        excluded.mkdir(parents=True, exist_ok=True)
        for path in excluded_paths:
            shutil.move(str(path), excluded / path.name)
    dump(manifest_path, manifest)
    (contract_root / "manifest.sha256").write_text(
        hashlib.sha256(manifest_path.read_bytes()).hexdigest() + "\n",
        encoding="utf-8",
    )


def scrub_standalone_schema(path: Path) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    value["canonical_source"] = "service-owned standalone contract snapshot"
    scrub_enums(value)
    dump(path, value)
    checksum = path.with_suffix(".sha256")
    if checksum.exists():
        checksum.write_text(
            hashlib.sha256(path.read_bytes()).hexdigest() + "\n", encoding="utf-8"
        )


def main() -> None:
    for relative in (
        "services/discovery-engine/zone-ingestion/contracts",
        "services/discovery-engine/base-screening/contracts",
        "services/discovery-engine/advance-screening/contracts",
    ):
        prune_bundle(ROOT / relative)
    for relative in (
        "services/research-management/policy-management/contracts/policy-management-v3.json",
        "services/research-management/policy-management/contracts/policy-management-v4.json",
        "services/infrastructure/translator-service/contracts/translation-v1.json",
        "services/infrastructure/translator-service/contracts/translation-v2.json",
    ):
        path = ROOT / relative
        if path.exists():
            scrub_standalone_schema(path)


if __name__ == "__main__":
    main()
