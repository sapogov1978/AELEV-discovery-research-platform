"""Validate the replaceable provider contract without admitting a release."""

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

    def test_provider_contract_requires_inference_and_lora(self) -> None:
        self.assertEqual(
            self.selection["provider_contract"],
            {
                "schema_version": 1,
                "task": "SENSOR_SURFACE",
                "required_capabilities": ["INFERENCE", "LORA_ADAPTER"],
                "admitted_release_digest": None,
            },
        )

    def test_expert_owns_its_labels_and_future_adapters(self) -> None:
        self.assertEqual(self.selection["owner"], "deep-screening")
        self.assertEqual(
            self.selection["execution"],
            {
                "placement": "SEPARATE_COMPUTE_MODULE",
                "runtime": "OWNER_CONNECTOR",
                "shared_with_advance_screening": False,
            },
        )
        self.assertEqual(self.selection["adaptation"]["method"], "LORA")
        self.assertEqual(self.selection["adaptation"]["label_owner"], "deep-screening")
        self.assertEqual(self.selection["adaptation"]["adapters"], [])

    def test_quality_first_family_is_selected_without_claiming_a_release(self) -> None:
        self.assertEqual(self.selection["schema_version"], "3.1.0")
        self.assertEqual(
            self.selection["family_selection"],
            {
                "decision": "ADR-0178",
                "policy": "QUALITY_FIRST_HEAVYWEIGHT",
                "primary_model_family": "Qwen3.8-Max",
                "repository": None,
                "revision": None,
                "artifact_digest": None,
                "automatic_lightweight_fallback": False,
            },
        )

    def test_compute_mode_is_explicit_and_never_falls_back_automatically(self) -> None:
        self.assertEqual(
            self.selection["compute_modes"],
            {
                "decision": "ADR-0179",
                "default": "LOCAL_RELEASE",
                "allowed": ["LOCAL_RELEASE", "REMOTE_PILOT"],
                "automatic_fallback": False,
                "requirements": {
                    "LOCAL_RELEASE": ["INFERENCE", "LORA_ADAPTER"],
                    "REMOTE_PILOT": ["INFERENCE", "REMOTE_PILOT"],
                },
                "remote_pilot": {
                    "provider": "ALIBABA_MODEL_STUDIO",
                    "model_id": "qwen3.8-max-0902",
                    "reasoning_effort": "xhigh",
                    "max_concurrency": 1,
                    "public_material_only": True,
                    "gateway_source": "compute-module/remote-pilot",
                    "gateway_release_digest": None,
                    "live_provider_validation": False,
                },
            },
        )

    def test_advance_limits_and_binary_schema_are_not_inherited(self) -> None:
        self.assertTrue(self.selection["limits"])
        self.assertTrue(all(v is None for v in self.selection["limits"].values()))
        self.assertIsNone(self.selection["decision_schema"])
        self.assertIsNone(self.selection["adaptation"]["min_new_operator_decisions"])

    def test_selection_does_not_claim_activation_or_admission(self) -> None:
        self.assertEqual(
            self.selection["status"],
            "REMOTE_PILOT_IMPLEMENTED_RELEASE_NOT_ADMITTED",
        )
        self.assertTrue(self.selection["runtime_connector_implemented"])

    def test_canonical_compute_recipe_does_not_select_an_engine_api(self) -> None:
        canonical_files = (
            self.root / "compose.compute.yml",
            self.root / "deployment" / "model-module.env.example",
            self.root / "src" / "deep_screening" / "runtime.py",
        )
        forbidden = (
            "MODEL_ENGINE",
            "/v1/models",
            "/v1/chat/completions",
            "deep_screening.model_module",
            "command: [model-module]",
        )
        combined = "\n".join(path.read_text() for path in canonical_files)
        for marker in forbidden:
            self.assertNotIn(marker, combined)


if __name__ == "__main__":
    unittest.main()
