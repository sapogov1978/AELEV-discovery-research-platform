"""Synthetic adapter checks, never operator labels or model admission."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SERVICE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SERVICE / "training-runtime"))
sys.path.insert(0, str(SERVICE / "host-runtime"))

from asc_mlx_contract import PROFILE  # noqa: E402
from asc_mlx_export import adapter_weights, export_adapter  # noqa: E402
from asc_mlx_runner import inventory, provenance  # noqa: E402

AVAILABLE = all(importlib.util.find_spec(name) for name in ("numpy", "safetensors"))
LIBRARY = os.environ.get("AELEV_ASC_TEST_GGUF_LIBRARY")
CONFIG = {
    "model_type": "qwen3",
    "architectures": ["Qwen3ForCausalLM"],
    "num_hidden_layers": 36,
    "hidden_size": 4096,
    "num_attention_heads": 32,
    "num_key_value_heads": 8,
    "head_dim": 128,
}


@unittest.skipUnless(AVAILABLE, "Requires the pinned native training dependencies")
class ExportTest(unittest.TestCase):
    def setUp(self) -> None:
        import numpy as np
        from safetensors.numpy import save_file

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.adapter = self.root / "candidate"
        self.adapter.mkdir()
        self.weights = {}
        random = np.random.default_rng(42)
        for layer in range(32, 36):
            for module, output in (("q_proj", 4096), ("v_proj", 1024)):
                name = f"model.layers.{layer}.self_attn.{module}"
                self.weights[name + ".lora_a"] = random.normal(
                    0, 0.001, (4096, 8)
                ).astype(np.float32)
                self.weights[name + ".lora_b"] = random.normal(
                    0, 0.001, (8, output)
                ).astype(np.float32)
        save_file(self.weights, str(self.adapter / "adapters.safetensors"))
        (self.adapter / "adapter_config.json").write_text(
            json.dumps(
                {
                    "fine_tune_type": "lora",
                    "num_layers": PROFILE["last_layers"],
                    "lora_parameters": {
                        "rank": PROFILE["rank"],
                        "scale": PROFILE["scale"],
                        "dropout": 0.0,
                        "keys": PROFILE["modules"],
                    },
                }
            )
        )
        self.result = {
            "owner": "advance-screening",
            "profile": PROFILE,
            **provenance(),
            "quality_admitted": False,
            "holdout_evaluated": False,
            "training_steps": 2,
            "validation_records": 2,
            "validation_loss_before": 4.0,
            "validation_loss_after": 3.0,
        }
        self.resign()

    def resign(self) -> None:
        files = inventory(self.adapter)
        files.pop("result.json", None)
        self.result["files"] = files
        payload = json.dumps(self.result).encode()
        (self.adapter / "result.json").write_bytes(payload)
        self.sha = hashlib.sha256(payload).hexdigest()

    def test_selected_profile_and_complete_factor_set(self) -> None:
        self.assertEqual(len(adapter_weights(self.adapter, self.sha, CONFIG)), 16)

    def test_tampered_result_or_tensor_fails(self) -> None:
        with self.assertRaisesRegex(ValueError, "DIGEST"):
            adapter_weights(self.adapter, "0" * 64, CONFIG)
        with (self.adapter / "adapters.safetensors").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "PROVENANCE"):
            adapter_weights(self.adapter, self.sha, CONFIG)

    def test_foreign_owner_admission_holdout_and_dependency_fail(self) -> None:
        for name, value in (
            ("owner", "deep-screening"),
            ("quality_admitted", True),
            ("holdout_evaluated", True),
            ("dependency_lock_sha256", "0" * 64),
        ):
            with self.subTest(name=name):
                original = copy.deepcopy(self.result)
                self.result[name] = value
                self.resign()
                with self.assertRaisesRegex(ValueError, "PROVENANCE"):
                    adapter_weights(self.adapter, self.sha, CONFIG)
                self.result = original
                self.resign()

    def test_missing_module_wrong_shape_and_nonfinite_fail(self) -> None:
        import numpy as np
        from safetensors.numpy import save_file

        for kind in ("missing", "shape", "nonfinite", "integer", "float64"):
            with self.subTest(kind=kind):
                changed = copy.deepcopy(self.weights)
                name = next(iter(changed))
                if kind == "missing":
                    changed.pop(name)
                elif kind == "shape":
                    changed[name] = changed[name].T
                elif kind == "integer":
                    changed[name] = changed[name].astype(np.int32)
                elif kind == "float64":
                    changed[name] = changed[name].astype(np.float64)
                else:
                    changed[name][0, 0] = np.nan
                save_file(changed, str(self.adapter / "adapters.safetensors"))
                self.resign()
                with self.assertRaisesRegex(ValueError, "TENSOR"):
                    adapter_weights(self.adapter, self.sha, CONFIG)

    def test_oversized_result_is_rejected_before_loading_tensors(self) -> None:
        (self.adapter / "result.json").write_bytes(b"x" * (32 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "SIZE_LIMIT"):
            adapter_weights(self.adapter, self.sha, CONFIG)

    def test_incomplete_or_nonfinite_training_report_fails(self) -> None:
        for name, value in (
            ("training_steps", 0),
            ("training_steps", True),
            ("validation_records", 1),
            ("validation_loss_before", float("nan")),
            ("validation_loss_after", -1.0),
        ):
            with self.subTest(name=name):
                original = copy.deepcopy(self.result)
                self.result[name] = value
                self.resign()
                with self.assertRaisesRegex(ValueError, "INCOMPLETE_TRAINING"):
                    adapter_weights(self.adapter, self.sha, CONFIG)
                self.result = original
                self.resign()

    def test_other_base_or_scale_is_not_silently_converted(self) -> None:
        for name, value in (("model_type", "qwen2"), ("num_hidden_layers", 32)):
            with self.assertRaisesRegex(ValueError, "ARCHITECTURE"):
                adapter_weights(self.adapter, self.sha, {**CONFIG, name: value})
        p = self.adapter / "adapter_config.json"
        c = json.loads(p.read_text())
        c["lora_parameters"]["scale"] = 20
        p.write_text(json.dumps(c))
        self.resign()
        with self.assertRaisesRegex(ValueError, "PROFILE"):
            adapter_weights(self.adapter, self.sha, CONFIG)

    def test_symlink_and_existing_output_fail(self) -> None:
        link = self.root / "link"
        link.symlink_to(self.adapter, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "SYMLINK"):
            adapter_weights(link, self.sha, CONFIG)
        with self.assertRaisesRegex(ValueError, "OUTPUT_PRESERVED"):
            export_adapter(self.adapter, self.sha, CONFIG, self.root, self.adapter)

    @unittest.skipUnless(LIBRARY, "Requires the verified pinned llama.cpp GGUF library")
    def test_real_gguf_roundtrip_and_mlx_delta_are_equal(self) -> None:
        import numpy as np

        output = self.root / "export"
        report = export_adapter(self.adapter, self.sha, CONFIG, Path(LIBRARY), output)
        import gguf

        reader = gguf.GGUFReader(output / "adapter.gguf")
        self.assertEqual(reader.fields["general.architecture"].contents(), "qwen3")
        self.assertEqual(reader.fields["general.type"].contents(), "adapter")
        self.assertEqual(reader.fields["adapter.type"].contents(), "lora")
        alpha = reader.fields["adapter.lora.alpha"].contents()
        self.assertEqual(alpha, 16)
        decoded = {tensor.name: tensor.data for tensor in reader.tensors}
        self.assertEqual(len(decoded), 16)
        x = np.random.default_rng(123).normal(0, 0.01, (1, 4096)).astype(np.float32)
        for layer in range(32, 36):
            for projection, target in (("q_proj", "attn_q"), ("v_proj", "attn_v")):
                mlx_name = f"model.layers.{layer}.self_attn.{projection}"
                gguf_name = f"blk.{layer}.{target}.weight"
                a, b = (
                    self.weights[mlx_name + ".lora_a"],
                    self.weights[mlx_name + ".lora_b"],
                )
                expected = PROFILE["scale"] * (x @ a) @ b
                actual = (
                    (alpha / PROFILE["rank"])
                    * (x @ decoded[gguf_name + ".lora_a"].T)
                    @ decoded[gguf_name + ".lora_b"].T
                )
                np.testing.assert_allclose(expected, actual, rtol=1e-5, atol=1e-8)
        self.assertTrue(report["roundtrip_verified"])
        self.assertFalse(report["engine_inference_verified"])
        self.assertFalse(report["quality_admitted"])
        self.assertEqual(
            report["adapter_bytes"], (output / "adapter.gguf").stat().st_size
        )

    @unittest.skipUnless(LIBRARY, "Requires the verified pinned llama.cpp GGUF library")
    def test_foreign_import_and_readback_error_do_not_create_success(self) -> None:
        with (
            patch.dict(
                sys.modules,
                {"gguf": type("Foreign", (), {"__file__": "/foreign/gguf.py"})},
            ),
            self.assertRaisesRegex(ValueError, "FOREIGN_GGUF"),
        ):
            export_adapter(
                self.adapter, self.sha, CONFIG, Path(LIBRARY), self.root / "foreign"
            )
        with (
            patch("numpy.array_equal", return_value=False),
            self.assertRaisesRegex(ValueError, "READBACK"),
        ):
            export_adapter(
                self.adapter, self.sha, CONFIG, Path(LIBRARY), self.root / "invalid"
            )
        self.assertFalse((self.root / "invalid/export.json").exists())


if __name__ == "__main__":
    unittest.main()
