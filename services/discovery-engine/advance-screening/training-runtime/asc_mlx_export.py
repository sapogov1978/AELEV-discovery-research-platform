"""Export only the selected MLX Qwen3 LoRA factors, without granting admission."""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from advance_screening.lora_gguf import emit_adapter  # noqa: E402

from asc_mlx_contract import PROFILE  # noqa: E402
from asc_mlx_runner import inventory, provenance, save_json  # noqa: E402


def adapter_weights(
    directory: Path, expected_result_sha256: str, config: dict[str, Any]
) -> dict[str, Any]:
    """Reject altered artifacts, unsupported modules, shapes and nonfinite values."""
    import hashlib

    import numpy as np

    # The dependency's public numpy loader has an incomplete PathLike annotation.
    load_file: Callable[[str], dict[str, Any]] = importlib.import_module(
        "safetensors.numpy"
    ).load_file

    result_path = directory / "result.json"
    if directory.is_symlink() or result_path.is_symlink():
        raise ValueError("ASC_MLX_EXPORT_SYMLINK")
    if (
        result_path.stat().st_size > 32 * 1024
        or (directory / "adapters.safetensors").stat().st_size > 4 * 1024**2
        or (directory / "adapter_config.json").stat().st_size > 16 * 1024
    ):
        raise ValueError("ASC_MLX_EXPORT_SIZE_LIMIT")
    payload = result_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected_result_sha256:
        raise ValueError("ASC_MLX_EXPORT_RESULT_DIGEST_MISMATCH")
    raw_result = json.loads(payload)
    if not isinstance(raw_result, dict):
        raise ValueError("ASC_MLX_EXPORT_PROVENANCE_INVALID")
    result = cast(dict[str, Any], raw_result)
    files = inventory(directory)
    files.pop("result.json", None)
    if (
        result.get("owner") != "advance-screening"
        or result.get("profile") != PROFILE
        or result.get("quality_admitted") is not False
        or result.get("holdout_evaluated") is not False
        or any(result.get(key) != value for key, value in provenance().items())
        or result.get("files") != files
        or set(files) != {"adapters.safetensors", "adapter_config.json"}
    ):
        raise ValueError("ASC_MLX_EXPORT_PROVENANCE_INVALID")
    if (
        type(result.get("training_steps")) is not int
        or not 1 <= result["training_steps"] <= 2000
        or type(result.get("validation_records")) is not int
        or not 2 <= result["validation_records"] <= 2000
        or any(
            type(result.get(key)) not in (int, float)
            or not math.isfinite(result[key])
            or result[key] < 0
            for key in ("validation_loss_before", "validation_loss_after")
        )
    ):
        raise ValueError("ASC_MLX_EXPORT_INCOMPLETE_TRAINING")
    adapter_config = json.loads((directory / "adapter_config.json").read_text())
    if adapter_config != {
        "fine_tune_type": "lora",
        "num_layers": PROFILE["last_layers"],
        "lora_parameters": {
            "rank": PROFILE["rank"],
            "scale": PROFILE["scale"],
            "dropout": 0.0,
            "keys": PROFILE["modules"],
        },
    }:
        raise ValueError("ASC_MLX_EXPORT_PROFILE_INVALID")
    # This exporter implements only the selected dense Qwen3 attention modules.
    if (
        config.get("model_type") != "qwen3"
        or config.get("architectures") != ["Qwen3ForCausalLM"]
        or config.get("num_hidden_layers") != 36
        or config.get("hidden_size") != 4096
        or config.get("num_attention_heads") != 32
        or config.get("num_key_value_heads") != 8
        or config.get("head_dim") != 128
    ):
        raise ValueError("ASC_MLX_EXPORT_BASE_ARCHITECTURE_INVALID")
    weights = load_file(str(directory / "adapters.safetensors"))
    expected: dict[str, tuple[int, int]] = {}
    for layer in range(36 - PROFILE["last_layers"], 36):
        for module, output in (("q_proj", 4096), ("v_proj", 1024)):
            name = f"model.layers.{layer}.self_attn.{module}"
            expected[name + ".lora_a"] = (4096, PROFILE["rank"])
            expected[name + ".lora_b"] = (PROFILE["rank"], output)
    if set(weights) != set(expected):
        raise ValueError("ASC_MLX_EXPORT_TENSOR_SET_INVALID")
    for name, value in weights.items():
        if (
            value.shape != expected[name]
            or value.dtype not in (np.dtype("float16"), np.dtype("float32"))
            or not np.isfinite(value).all()
        ):
            raise ValueError("ASC_MLX_EXPORT_TENSOR_INVALID")
    return weights


def export_adapter(
    directory: Path,
    expected_result_sha256: str,
    config: dict[str, Any],
    library: Path,
    destination: Path,
) -> dict[str, Any]:
    """Write an F32 GGUF adapter using the verified pinned engine's writer."""
    import hashlib

    import numpy as np

    if destination.exists() or destination.is_symlink():
        raise ValueError("ASC_MLX_EXPORT_OUTPUT_PRESERVED")
    weights = adapter_weights(directory, expected_result_sha256, config)
    sys.path.insert(0, str(library))
    try:
        gguf = importlib.import_module("gguf")
        location = gguf.__file__
        if location is None or not Path(location).resolve().is_relative_to(
            library.resolve()
        ):
            raise ValueError("ASC_MLX_EXPORT_FOREIGN_GGUF_LIBRARY")
    finally:
        sys.path.remove(str(library))
    names = gguf.get_tensor_name_map(gguf.MODEL_ARCH.QWEN3, 36)
    tensors: dict[str, Any] = {}
    for name, value in sorted(weights.items()):
        base, suffix = name.rsplit(".", 1)
        mapped = names.get_name(base + ".weight", try_suffixes=(".weight",))
        if mapped is None:
            raise ValueError("ASC_MLX_EXPORT_UNKNOWN_TENSOR_MAPPING")
        # MLX: scale * (x @ A) @ B. GGUF: (alpha / rank) * B @ A.
        # Transpose both factors; Qwen3 q/v projections have no RoPE permutation.
        tensors[mapped + "." + suffix] = np.ascontiguousarray(value.T, dtype=np.float32)
    alpha = float(PROFILE["scale"] * PROFILE["rank"])
    if not math.isfinite(alpha):
        raise ValueError("ASC_MLX_EXPORT_SCALE_INVALID")
    destination.mkdir(mode=0o700)
    output = destination / "adapter.gguf"
    output_sha = emit_adapter(library, output, tensors, alpha, expected_result_sha256)
    report = {
        "owner": "advance-screening",
        "schema_version": 1,
        "format": "GGUF_LORA_F32",
        "profile": PROFILE,
        **provenance(),
        "engine_package_sha256": hashlib.sha256(
            (library.parent.parent / "package.json").read_bytes()
        ).hexdigest(),
        "llama_cpp_revision": json.loads(
            (library.parent.parent / "model-lock.json").read_text()
        )["llama_cpp_revision"],
        "base_config_canonical_sha256": hashlib.sha256(
            json.dumps(config, sort_keys=True).encode()
        ).hexdigest(),
        "exporter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "gguf_writer_sha256": hashlib.sha256(
            (
                Path(__file__).resolve().parents[1]
                / "src/advance_screening/lora_gguf.py"
            ).read_bytes()
        ).hexdigest(),
        "training_result_sha256": expected_result_sha256,
        "adapter_sha256": output_sha,
        "adapter_bytes": output.stat().st_size,
        "tensor_count": len(tensors),
        "lora_alpha": alpha,
        "roundtrip_verified": True,
        "engine_inference_verified": False,
        "quality_admitted": False,
        "holdout_evaluated": False,
    }
    save_json(destination / "export.json", report)
    return report


def main() -> None:
    """Run only after the owner wrapper verifies the source and engine package."""
    import hashlib

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--result-sha256", required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    if args.config.is_symlink():
        raise ValueError("ASC_MLX_EXPORT_SYMLINK")
    if args.config.stat().st_size > 64 * 1024:
        raise ValueError("ASC_MLX_EXPORT_SIZE_LIMIT")
    payload = args.config.read_bytes()
    if hashlib.sha256(payload).hexdigest() != args.config_sha256:
        raise ValueError("ASC_MLX_EXPORT_CONFIG_DIGEST_MISMATCH")
    export_adapter(
        args.adapter,
        args.result_sha256,
        json.loads(payload),
        args.library,
        args.destination,
    )


if __name__ == "__main__":
    main()
