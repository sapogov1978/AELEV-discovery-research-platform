"""Validate the opaque provider contract without admitting a release."""

import json
import unittest
from pathlib import Path
from typing import Any


class ModelSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.selection: dict[str, Any] = json.loads(
            (self.root / "model-selection.json").read_bytes()
        )

    def test_task_contract_is_provider_neutral(self) -> None:
        self.assertEqual(
            self.selection["task_contract"],
            {
                "schema_version": 1,
                "task": "SENSOR_SURFACE",
                "required_capabilities": ["INFERENCE"],
                "admitted_release_digest": None,
            },
        )

    def test_provider_is_opaque_and_not_implemented_here(self) -> None:
        self.assertEqual(self.selection["owner"], "deep-screening")
        self.assertEqual(
            self.selection["provider"],
            {
                "placement": "OPAQUE",
                "implementation_in_repository": False,
                "image_digest": None,
                "automatic_fallback": False,
            },
        )
        self.assertEqual(
            self.selection["execution"],
            {
                "runtime": "OWNER_CONNECTOR",
                "shared_with_advance_screening": False,
            },
        )

    def test_selection_does_not_claim_activation_or_admission(self) -> None:
        self.assertEqual(self.selection["schema_version"], "4.0.0")
        self.assertEqual(self.selection["status"], "OPAQUE_PROVIDER_NOT_ADMITTED")
        self.assertFalse(self.selection["admission"]["live_provider_validation"])

    def test_canonical_compute_recipe_cannot_configure_provider_internals(self) -> None:
        canonical_files = (
            self.root / "compose.compute.yml",
            self.root / "deployment" / "model-module.env.example",
            self.root / "compute-runtime" / "station.py",
            self.root / "src" / "deep_screening" / "model_connector.py",
        )
        forbidden = (
            "MODEL_ENGINE",
            "REMOTE_PROVIDER",
            "REMOTE_PILOT",
            "/v1/models",
            "/v1/chat/completions",
            "qwen",
            "aliyun",
        )
        combined = "\n".join(path.read_text().lower() for path in canonical_files)
        for marker in forbidden:
            self.assertNotIn(marker.lower(), combined)


if __name__ == "__main__":
    unittest.main()
