"""Small real Metal math checks, NOT an 8B training or quality admission."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "training-runtime"))

from asc_mlx_contract import PROFILE  # noqa: E402
from asc_mlx_runner import (  # noqa: E402
    boolean_logits,
    prepare,
    provenance,
    smoothed_boolean_loss,
    train,
)
from test_training_runtime import capsule  # noqa: E402

AVAILABLE = importlib.util.find_spec("mlx") is not None


@unittest.skipUnless(AVAILABLE, "Requires the pinned native MLX environment")
class MetalLossTest(unittest.TestCase):
    def test_single_position_head_matches_full_qwen_logits(self) -> None:
        import mlx.core as mx
        from mlx_lm.models.qwen3 import Model, ModelArgs

        for tied in (True, False):
            model = Model(
                ModelArgs(
                    model_type="qwen3",
                    hidden_size=32,
                    num_hidden_layers=1,
                    intermediate_size=64,
                    num_attention_heads=2,
                    rms_norm_eps=1e-6,
                    vocab_size=64,
                    num_key_value_heads=1,
                    max_position_embeddings=128,
                    head_dim=16,
                    tie_word_embeddings=tied,
                    rope_theta=10000.0,
                )
            )
            inputs = mx.array([[1, 2, 3, 4]])
            expected = model(inputs)[:, -1:, :]
            actual = boolean_logits(model, inputs)
            self.assertEqual(actual.shape, (1, 1, 64))
            self.assertTrue(bool(mx.allclose(expected, actual, atol=1e-5).item()))

    def test_prepare_sets_memory_budgets_before_loading_weights(self) -> None:
        """No base weights are loaded in this order-of-operations regression."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "quantized"
            events = []

            def convert(*args, **kwargs):
                events.append("convert")
                destination.mkdir()

            with (
                patch(
                    "mlx.core.set_cache_limit",
                    side_effect=lambda n: events.append(("cache", n)),
                ),
                patch(
                    "mlx.core.set_memory_limit",
                    side_effect=lambda n: events.append(("limit", n)),
                ),
                patch("mlx_lm.convert.convert", side_effect=convert),
            ):
                prepare(root / "source", destination)
            self.assertEqual(
                events, [("cache", 128 * 1024**2), ("limit", 8 * 1024**3), "convert"]
            )
            self.assertFalse(
                json.loads((destination / "asc-inventory.json").read_text())[
                    "quality_admitted"
                ]
            )

    def test_executor_updates_a_tiny_synthetic_qwen_adapter(self) -> None:
        """Exercise real gradients/artifacts, not the selected 8B weights."""
        import mlx.core as mx
        import mlx.nn as nn
        from mlx_lm.models.qwen3 import Model, ModelArgs

        mx.random.seed(42)
        model = Model(
            ModelArgs(
                model_type="qwen3",
                hidden_size=64,
                num_hidden_layers=4,
                intermediate_size=128,
                num_attention_heads=4,
                rms_norm_eps=1e-6,
                vocab_size=64,
                num_key_value_heads=2,
                max_position_embeddings=128,
                head_dim=16,
                tie_word_embeddings=False,
                rope_theta=10000.0,
            )
        )
        nn.quantize(model, group_size=64, bits=4)
        block_type = type(model.layers[0])
        original_call = block_type.__call__
        self.addCleanup(setattr, block_type, "__call__", original_call)

        class Tokenizer:
            def apply_chat_template(self, messages, **kwargs):
                return "synthetic prompt"

            def encode(self, text, **kwargs):
                if text.endswith("true"):
                    return [7] if text == "true" else [5, 6, 7]
                if text.endswith("false"):
                    return [8] if text == "false" else [5, 6, 8]
                return [5, 6]

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = root / "base"
            base.mkdir()
            (base / "asc-inventory.json").write_text(
                json.dumps(
                    {
                        "owner": "advance-screening",
                        "profile": PROFILE,
                        "files": {},
                        **provenance(),
                    }
                )
            )
            request = root / "request.json"
            payload = json.dumps(capsule()).encode()
            request.write_bytes(payload)
            output = root / "candidate"
            with patch("mlx_lm.load", return_value=(model, Tokenizer())):
                train(base, request, hashlib.sha256(payload).hexdigest(), output)
            report = json.loads((output / "result.json").read_text())
            self.assertEqual(report["training_steps"], 2)
            self.assertFalse(report["quality_admitted"])
            self.assertFalse(report["holdout_evaluated"])
            weights = mx.load(str(output / "adapters.safetensors"))
            self.assertTrue(
                any(
                    bool(mx.any(value != 0).item())
                    for name, value in weights.items()
                    if name.endswith(".lora_b")
                )
            )

    def test_loss_matches_soft_binary_targets_for_both_labels(self) -> None:
        import mlx.core as mx

        self.assertTrue(mx.metal.is_available())
        logits = mx.array([[[math.log(0.8), math.log(0.2)]]])
        for target, expected in (
            (0, -0.9 * math.log(0.8) - 0.1 * math.log(0.2)),
            (1, -0.1 * math.log(0.8) - 0.9 * math.log(0.2)),
        ):
            actual = smoothed_boolean_loss(logits, mx.array([[target]]), 0, 1)
            self.assertAlmostEqual(float(actual.item()), expected, places=6)

    def test_gradient_targets_90_10_not_hard_labels(self) -> None:
        import mlx.core as mx

        def loss(logits):
            return smoothed_boolean_loss(logits, mx.array([[0]]), 0, 1)

        gradient = mx.grad(loss)(mx.array([[[0.0, 0.0]]]))
        self.assertAlmostEqual(float(gradient[0, 0, 0].item()), -0.4, places=6)
        self.assertAlmostEqual(float(gradient[0, 0, 1].item()), 0.4, places=6)


if __name__ == "__main__":
    unittest.main()
