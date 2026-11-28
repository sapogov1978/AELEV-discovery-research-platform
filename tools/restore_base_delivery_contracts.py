#!/usr/bin/env python3
"""Restore Base's required delivery contracts from a pinned DRP Git artifact."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from tools.prune_contract_artifacts import closure, dump, prune_bundle, refs

ROOT = Path(__file__).resolve().parents[1]
SOURCE_COMMIT = "f090391c63e4d1c006032b7922b59144615cb70b"
SOURCE_PREFIX = "services/discovery-engine/advance-screening/contracts/"
DELIVERY_EVENTS = (
    "DiscoveryDeliveryRecorded",
    "DiscoveryDeliveryAcknowledged",
    "DiscoveryDeliveryReplayRequested",
)
REQUIRED_EVENTS = (*DELIVERY_EVENTS, "DomainDelegationSnapshot")


def source(relative: str) -> bytes:
    return subprocess.run(
        ["git", "show", SOURCE_COMMIT + ":" + SOURCE_PREFIX + relative],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout


def merge(target: dict[str, Any], selected: dict[str, Any]) -> None:
    for name, value in selected.items():
        if name in target and target[name] != value:
            raise ValueError("EXISTING_BASE_CONTRACT_DIFFERS:" + name)
        target[name] = copy.deepcopy(value)


def main() -> None:
    bundle = ROOT / "services/discovery-engine/base-screening/contracts"
    manifest = json.loads((bundle / "manifest.json").read_text())
    original_source_manifest = source("manifest.json")
    source_manifest = json.loads(original_source_manifest)
    loaded: dict[str, Any] = {}
    for relative in (
        "asyncapi.json",
        "schemas/events.schema.json",
        "schemas/common.schema.json",
    ):
        raw = source(relative)
        if hashlib.sha256(raw).hexdigest() != source_manifest["files"][relative]:
            raise ValueError("PINNED_SOURCE_CONTRACT_HASH_MISMATCH:" + relative)
        loaded[relative] = json.loads(raw)
    asyncapi = json.loads((bundle / "asyncapi.json").read_text())
    events = json.loads((bundle / "schemas/events.schema.json").read_text())
    common = json.loads((bundle / "schemas/common.schema.json").read_text())
    event_definitions = closure(
        loaded["schemas/events.schema.json"]["$defs"], set(DELIVERY_EVENTS)
    )
    if not set(DELIVERY_EVENTS) <= set(event_definitions):
        raise ValueError("PINNED_DELIVERY_EVENT_DEFINITION_MISSING")
    messages = {
        name: loaded["asyncapi.json"]["components"]["messages"][name]
        for name in DELIVERY_EVENTS
    }
    common_roots = refs(
        {"$defs": event_definitions}, external="common.schema.json"
    ) | refs({"components": {"messages": messages}}, external="common.schema.json")
    common_definitions = closure(
        loaded["schemas/common.schema.json"]["$defs"], common_roots
    )
    merge(events["$defs"], event_definitions)
    merge(common["$defs"], common_definitions)
    merge(asyncapi["components"]["messages"], messages)
    channels = {
        name: channel
        for name, channel in loaded["asyncapi.json"].get("channels", {}).items()
        if any(event in DELIVERY_EVENTS for event in channel.get("messages", {}))
    }
    merge(asyncapi.setdefault("channels", {}), channels)
    operations = {
        name: operation
        for name, operation in loaded["asyncapi.json"].get("operations", {}).items()
        if operation.get("channel", {}).get("$ref", "").rsplit("/", 1)[-1] in channels
    }
    merge(asyncapi.setdefault("operations", {}), operations)
    manifest["artifact_version"] = "1.0.2"
    manifest["events"] = list(dict.fromkeys([*manifest["events"], *DELIVERY_EVENTS]))
    manifest["required_events"] = list(REQUIRED_EVENTS)
    manifest["required_events_provenance"] = {
        "source_commit": SOURCE_COMMIT,
        "source_artifact_path": SOURCE_PREFIX,
        "source_manifest_sha256": hashlib.sha256(original_source_manifest).hexdigest(),
        "purpose": "Preserve the declared durable delivery runtime and immutable addressed history",
    }
    dump(bundle / "asyncapi.json", asyncapi)
    dump(bundle / "schemas/events.schema.json", events)
    dump(bundle / "schemas/common.schema.json", common)
    dump(bundle / "manifest.json", manifest)
    prune_bundle(bundle)


if __name__ == "__main__":
    main()
