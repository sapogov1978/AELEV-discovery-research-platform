"""Bounded native MLX QLoRA computation; outputs are unadmitted candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any

from asc_mlx_contract import PROFILE, read_request, tokenize_target


def smoothed_boolean_loss(logits, targets, true_token: int, false_token: int):
    """Soft 90/10 targets for the two literals; no score-field supervision."""
    import mlx.core as mx
    import mlx.nn as nn

    opposite = mx.where(targets == true_token, false_token, true_token)
    return PROFILE["selected_class_target"] * nn.losses.cross_entropy(
        logits, targets, reduction="mean"
    ) + PROFILE["opposite_class_target"] * nn.losses.cross_entropy(
        logits, opposite, reduction="mean"
    )


def boolean_logits(model, inputs):
    """The fixed one-token target needs one position, not a sequence/vocab slab."""
    hidden = model.model(inputs)[:, -1:, :]
    if model.args.tie_word_embeddings:
        return model.model.embed_tokens.as_linear(hidden)
    return model.lm_head(hidden)


def inventory(directory: Path) -> dict[str, dict[str, int | str]]:
    result: dict[str, dict[str, int | str]] = {}
    for path in sorted(directory.iterdir()):
        if path.is_symlink():
            raise ValueError("ASC_MLX_ARTIFACT_SYMLINK")
        if path.is_file():
            with path.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            result[path.name] = {"sha256": sha, "bytes": path.stat().st_size}
    return result


def save_json(path: Path, value: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def provenance() -> dict[str, str]:
    result = {
        name: hashlib.sha256(
            Path(__file__).with_name(filename).read_bytes()
        ).hexdigest()
        for name, filename in (
            ("source_lock_sha256", "source-lock.json"),
            ("dependency_lock_sha256", "poetry.lock"),
            ("executor_sha256", "asc_mlx_runner.py"),
            ("input_contract_sha256", "asc_mlx_contract.py"),
        )
    }
    result["training_protocol_sha256"] = hashlib.sha256(
        (
            Path(__file__).resolve().parents[1]
            / "src/advance_screening/training_protocol.py"
        ).read_bytes()
    ).hexdigest()
    result["optimizer_input_sha256"] = hashlib.sha256(
        (
            Path(__file__).resolve().parents[1]
            / "src/advance_screening/optimizer_input.py"
        ).read_bytes()
    ).hexdigest()
    return result


def memory_budget() -> None:
    """Apply the same native allocation limits before either model-loading path."""
    import mlx.core as mx

    mx.set_cache_limit(128 * 1024**2)
    mx.set_memory_limit(8 * 1024**3)


def prepare(source: Path, destination: Path) -> None:
    from mlx_lm.convert import convert

    memory_budget()
    convert(
        str(source),
        str(destination),
        quantize=True,
        q_bits=PROFILE["quantization_bits"],
        q_group_size=PROFILE["quantization_group_size"],
        trust_remote_code=False,
    )
    save_json(
        destination / "asc-inventory.json",
        {
            "owner": "advance-screening",
            "profile": PROFILE,
            **provenance(),
            "quality_admitted": False,
            "files": inventory(destination),
        },
    )


def train(base: Path, request: Path, request_sha: str, destination: Path) -> None:
    # Validate before importing the accelerator or touching large weights.
    capsule = read_request(request.read_bytes(), request_sha)
    if destination.exists():
        raise ValueError("ASC_MLX_OUTPUT_ALREADY_EXISTS")
    manifest = json.loads((base / "asc-inventory.json").read_text())
    files = inventory(base)
    files.pop("asc-inventory.json", None)
    if (
        manifest.get("owner") != "advance-screening"
        or manifest.get("files") != files
        or manifest.get("profile") != PROFILE
        or any(manifest.get(key) != value for key, value in provenance().items())
    ):
        raise ValueError("ASC_MLX_BASE_DIGEST_MISMATCH")

    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim
    from mlx.utils import tree_flatten
    from mlx_lm import load
    from mlx_lm.tuner.trainer import grad_checkpoint
    from mlx_lm.tuner.utils import linear_to_lora_layers

    memory_budget()
    mx.random.seed(PROFILE["seed"])
    model, tokenizer = load(str(base), tokenizer_config={"trust_remote_code": False})
    rows = [(row, tokenize_target(tokenizer, row)) for row in capsule["records"]]
    true_token = tokenizer.encode("true", add_special_tokens=False)[0]
    false_token = tokenizer.encode("false", add_special_tokens=False)[0]
    training = [tokens for row, tokens in rows if row["split"] == "TRAIN"]
    validation = [tokens for row, tokens in rows if row["split"] == "VALIDATION"]
    model.freeze()
    linear_to_lora_layers(
        model,
        PROFILE["last_layers"],
        {
            "rank": PROFILE["rank"],
            "scale": PROFILE["scale"],
            "dropout": 0.0,
            "keys": PROFILE["modules"],
        },
    )
    grad_checkpoint(model.layers[0])
    optimizer = optim.Adam(learning_rate=PROFILE["learning_rate"])

    def loss(current, tokens, target_start):
        if target_start != len(tokens) - 1:
            raise ValueError("ASC_MLX_SINGLE_BOOLEAN_TARGET_REQUIRED")
        inputs = mx.array([tokens[:-1]])
        logits = boolean_logits(current, inputs)
        targets = mx.array([tokens[target_start:]])
        # Operator labels stay hard/binary. Only the optimization target is
        # smoothed over the two boolean tokens, not over the whole vocabulary.
        return smoothed_boolean_loss(logits, targets, true_token, false_token)

    def evaluate():
        model.eval()
        losses = [
            float(loss(model, tokens, start).item()) for tokens, start in validation
        ]
        model.train()
        return sum(losses) / len(losses)

    destination.mkdir(mode=0o700)
    before = evaluate()
    if not math.isfinite(before):
        raise ValueError("ASC_MLX_NONFINITE_VALIDATION_LOSS")
    loss_and_grad = nn.value_and_grad(model, loss)
    started = time.monotonic()
    # Exactly one deterministic pass. No HOLDOUT or generated labels are loaded.
    for index, (tokens, start) in enumerate(training):
        value, gradients = loss_and_grad(model, tokens, start)
        optimizer.update(model, gradients)
        mx.eval(model.parameters(), optimizer.state)
        loss_value = float(value.item())
        if not math.isfinite(loss_value):
            raise ValueError("ASC_MLX_NONFINITE_TRAINING_LOSS")
        print(
            json.dumps(
                {
                    "event": "mlx_training_step",
                    "step": index + 1,
                    "steps": len(training),
                    "loss": loss_value,
                }
            ),
            flush=True,
        )
        mx.clear_cache()
    after = evaluate()
    if not math.isfinite(after):
        raise ValueError("ASC_MLX_NONFINITE_VALIDATION_LOSS")
    weights = dict(tree_flatten(model.trainable_parameters()))
    if not weights or not all(
        bool(mx.all(mx.isfinite(value)).item()) for value in weights.values()
    ):
        raise ValueError("ASC_MLX_ADAPTER_NONFINITE")
    mx.save_safetensors(str(destination / "adapters.safetensors"), weights)
    with (destination / "adapters.safetensors").open("r+b") as stream:
        os.fsync(stream.fileno())
    save_json(
        destination / "adapter_config.json",
        {
            "fine_tune_type": "lora",
            "num_layers": PROFILE["last_layers"],
            "lora_parameters": {
                "rank": PROFILE["rank"],
                "scale": PROFILE["scale"],
                "dropout": 0.0,
                "keys": PROFILE["modules"],
            },
        },
    )
    save_json(
        destination / "result.json",
        {
            "owner": "advance-screening",
            "profile": PROFILE,
            **provenance(),
            "quality_admitted": False,
            "request_sha256": request_sha,
            "base_inventory_sha256": hashlib.sha256(
                (base / "asc-inventory.json").read_bytes()
            ).hexdigest(),
            "training_steps": len(training),
            "validation_records": len(validation),
            "validation_loss_before": before,
            "validation_loss_after": after,
            "holdout_evaluated": False,
            "elapsed_seconds": time.monotonic() - started,
            "peak_mlx_bytes": mx.get_peak_memory(),
            "files": inventory(destination),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "train"))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--request-sha256")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.source, args.destination)
    elif args.request is None or args.request_sha256 is None:
        parser.error("train requires --request and --request-sha256")
    else:
        train(args.source, args.request, args.request_sha256, args.destination)
