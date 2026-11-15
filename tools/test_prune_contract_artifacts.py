"""Retained context schemas must keep their indirect common-type dependencies."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import prune_contract_artifacts as prune


class PruneContractArtifactsTests(unittest.TestCase):
    def test_required_runtime_protocol_cannot_be_silently_removed(self) -> None:
        for available, selected, error in (
            ({}, [], "REQUIRED_CONTRACT_DEFINITION_MISSING"),
            (
                {"RequiredFrame": {}, "DiscoveryStageCommand": {}},
                ["DiscoveryStageCommand"],
                "REQUIRED_CONTRACT_NOT_SELECTED",
            ),
        ):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temporary:
                bundle = Path(temporary)
                manifest = {
                    "events": selected,
                    "required_events": ["RequiredFrame"],
                }
                (bundle / "manifest.json").write_text(json.dumps(manifest))
                (bundle / "asyncapi.json").write_text(
                    json.dumps({"components": {"messages": available}})
                )
                before = {p.name: p.read_bytes() for p in bundle.iterdir()}
                with self.assertRaisesRegex(ValueError, error):
                    prune.prune_bundle(bundle)
                self.assertEqual(
                    {p.name: p.read_bytes() for p in bundle.iterdir()}, before
                )

    def test_declared_history_survives_prefix_filter_and_missing_history_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            bundle = root / "contracts"
            (bundle / "schemas").mkdir(parents=True)
            documents = {
                "manifest.json": {"historical_events": ["RetainedHistoricalEvent"]},
                "asyncapi.json": {
                    "info": {},
                    "components": {
                        "messages": {
                            "DiscoveryStageCommand": {},
                            "RetainedHistoricalEvent": {},
                            "UnrelatedRemovedEvent": {},
                        }
                    },
                },
                "schemas/events.schema.json": {
                    "$defs": {
                        "DiscoveryStageCommand": {},
                        "RetainedHistoricalEvent": {},
                        "UnrelatedRemovedEvent": {},
                    }
                },
                "schemas/common.schema.json": {"$defs": {}},
            }
            for relative, value in documents.items():
                (bundle / relative).write_text(json.dumps(value))
            with patch.object(prune, "ROOT", root):
                prune.prune_bundle(bundle)
                artifact = json.loads((bundle / "asyncapi.json").read_text())
                self.assertEqual(
                    set(artifact["components"]["messages"]),
                    {"DiscoveryStageCommand", "RetainedHistoricalEvent"},
                )
                del artifact["components"]["messages"]["RetainedHistoricalEvent"]
                (bundle / "asyncapi.json").write_text(json.dumps(artifact))
                before = (bundle / "manifest.json").read_bytes()
                with self.assertRaisesRegex(
                    ValueError, "HISTORICAL_CONTRACT_DEFINITION_MISSING"
                ):
                    prune.prune_bundle(bundle)
                self.assertEqual((bundle / "manifest.json").read_bytes(), before)

    def test_retained_context_keeps_common_reference_closure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="drp-contract-closure-") as temporary:
            root = Path(temporary) / "repo"
            bundle = root / "contracts"
            schemas = bundle / "schemas"
            schemas.mkdir(parents=True)
            documents = {
                "manifest.json": {
                    "artifact_version": "fixture",
                    "events": ["DiscoveryStageCommand"],
                },
                "asyncapi.json": {
                    "info": {},
                    "channels": {},
                    "operations": {},
                    "components": {
                        "messages": {
                            "DiscoveryStageCommand": {
                                "payload": {
                                    "$ref": (
                                        "schemas/events.schema.json"
                                        "#/$defs/DiscoveryStageCommand"
                                    )
                                }
                            }
                        }
                    },
                },
                "schemas/events.schema.json": {
                    "$defs": {
                        "DiscoveryStageCommand": {
                            "$ref": "discovery-cascade.schema.json#/$defs/Context"
                        }
                    }
                },
                "schemas/discovery-cascade.schema.json": {
                    "$defs": {
                        "Context": {
                            "properties": {
                                "features": {
                                    "$ref": "common.schema.json#/$defs/StructuredValue"
                                }
                            }
                        }
                    }
                },
                "schemas/common.schema.json": {
                    "$defs": {
                        "Sha256": {"type": "string"},
                        "StructuredValue": {
                            "properties": {"digest": {"$ref": "#/$defs/Sha256"}}
                        },
                        "Unreferenced": {"type": "number"},
                    }
                },
            }
            for relative, value in documents.items():
                (bundle / relative).write_text(json.dumps(value), encoding="utf-8")
            with patch.object(prune, "ROOT", root):
                prune.prune_bundle(bundle)
                common = json.loads((schemas / "common.schema.json").read_text())
                self.assertEqual(set(common["$defs"]), {"StructuredValue", "Sha256"})
                manifest = json.loads((bundle / "manifest.json").read_text())
                self.assertEqual(
                    manifest["files"]["schemas/common.schema.json"],
                    hashlib.sha256(
                        (schemas / "common.schema.json").read_bytes()
                    ).hexdigest(),
                )
                before = {
                    p.relative_to(bundle): p.read_bytes()
                    for p in bundle.rglob("*")
                    if p.is_file()
                }
                prune.prune_bundle(bundle)
                after = {
                    p.relative_to(bundle): p.read_bytes()
                    for p in bundle.rglob("*")
                    if p.is_file()
                }
                self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
