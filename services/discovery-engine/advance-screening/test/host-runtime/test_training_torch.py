"""Tiny CPU tensor checks; NOT an NVIDIA or real Qwen3-8B training run."""

from __future__ import annotations

import importlib.util
import math
import unittest
from typing import Any

from advance_screening.cuda_optimizer import adapted_model, boolean_loss, optimize

AVAILABLE = all(
    importlib.util.find_spec(name) is not None
    for name in ("torch", "peft", "transformers")
)


class TinyTokenizer:
    def apply_chat_template(self, messages: list[dict[str, str]], **_: Any) -> str:
        return messages[-1]["content"]

    def encode(self, text: str, **_: Any) -> list[int]:
        prefix = [1, 5 if text.startswith("negative") else 2]
        if text in {"true", "false"}:
            return [3 if text == "true" else 4]
        for literal, token in (("true", 3), ("false", 4)):
            if text.endswith(literal):
                return prefix + [token]
        return prefix


@unittest.skipUnless(AVAILABLE, "Requires isolated PyTorch/PEFT diagnostic environment")
class TensorTest(unittest.TestCase):
    def test_smoothed_binary_loss_matches_math_and_has_real_gradient(self) -> None:
        import torch

        logits = torch.tensor([[0.2, -0.4, 0.9]], requires_grad=True)
        value = boolean_loss(torch, logits, 2, 1)
        expected = -(
            0.9 * torch.log_softmax(logits, -1)[0, 2]
            + 0.1 * torch.log_softmax(logits, -1)[0, 1]
        )
        self.assertTrue(torch.allclose(value, expected))
        value.backward()
        self.assertTrue(torch.isfinite(logits.grad).all())
        self.assertGreater(float(logits.grad.abs().sum()), 0)

    def test_full_tiny_qwen_step_changes_only_lora_and_saves_adapter(self) -> None:
        import tempfile
        from pathlib import Path

        import peft
        import torch
        from safetensors.torch import load_file
        from transformers import Qwen3Config, Qwen3ForCausalLM

        torch.manual_seed(42)
        torch.set_num_threads(1)
        base = Qwen3ForCausalLM(
            Qwen3Config(
                hidden_size=16,
                intermediate_size=32,
                num_hidden_layers=4,
                num_attention_heads=2,
                num_key_value_heads=1,
                head_dim=8,
                vocab_size=32,
                max_position_embeddings=128,
                attention_dropout=0.0,
            )
        )
        model = adapted_model(base, peft)
        before = {
            name: value.detach().clone() for name, value in model.named_parameters()
        }
        records = [
            {
                "split": split,
                "label": label,
                "messages": [
                    {"role": "system", "content": "fixture"},
                    {"role": "user", "content": content},
                ],
            }
            for split in ("TRAIN", "VALIDATION")
            for label, content in (
                ("SUBJECT_MATCH", "positive"),
                ("SUBJECT_MISMATCH", "negative"),
            )
        ]
        metrics = optimize(model, TinyTokenizer(), records, torch)
        self.assertEqual(metrics["training_steps"], 2)
        self.assertEqual(metrics["validation_records"], 2)
        self.assertTrue(math.isfinite(metrics["validation_loss_after"]))
        self.assertTrue(
            any(
                not torch.equal(value, before[name])
                for name, value in model.named_parameters()
                if value.requires_grad
            )
        )
        for name, value in model.named_parameters():
            if not value.requires_grad:
                self.assertTrue(torch.equal(value, before[name]))
            else:
                self.assertIn("lora_", name)
        with tempfile.TemporaryDirectory() as directory:
            model.save_pretrained(directory, safe_serialization=True)
            weights = load_file(str(Path(directory) / "adapter_model.safetensors"))
            self.assertEqual(len(weights), 16)
            self.assertTrue(all("lora_" in name for name in weights))
