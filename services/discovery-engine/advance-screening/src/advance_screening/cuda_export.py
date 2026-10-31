"""Verify and export the selected PEFT factors to the pinned llama.cpp format."""

from __future__ import annotations

import importlib
import math
import re
from pathlib import Path
from typing import Any, cast

from .cuda_optimizer import SERVICE, digest
from .lora_gguf import emit_adapter, library_module
from .training_protocol import CUDA_PROFILE, OWNER, read, write


def factors(directory: Path, result_sha256: str) -> dict[str, Any]:
    """Reject extra modules, altered provenance, unbounded or nonfinite tensors."""
    result_path = directory / "result.json"
    result = read(result_path, limit=32768)
    if (
        digest(result_path) != result_sha256
        or result.get("owner") != OWNER
        or result.get("profile") != CUDA_PROFILE
        or result.get("quality_admitted") is not False
        or result.get("holdout_evaluated") is not False
        or result.get("request_sha256") != directory.name
        or result.get("dependency_lock_sha256")
        != digest(SERVICE / "cuda-training-runtime/poetry.lock")
        or result.get("source_lock_sha256")
        != digest(SERVICE / "training-runtime/source-lock.json")
        or result.get("executor_sha256")
        != digest(Path(__file__).with_name("cuda_optimizer.py"))
        or result.get("optimizer_input_sha256")
        != digest(Path(__file__).with_name("optimizer_input.py"))
        or result.get("training_protocol_sha256")
        != digest(Path(__file__).with_name("training_protocol.py"))
    ):
        raise ValueError("ASC_CUDA_EXPORT_PROVENANCE_INVALID")
    if (
        type(result.get("training_steps")) is not int
        or not 1 <= result["training_steps"] <= 2000
        or type(result.get("validation_records")) is not int
        or not 2 <= result["validation_records"] <= 2000
        or any(
            type(result.get(key)) not in (float, int)
            or not math.isfinite(result[key])
            or result[key] < 0
            for key in ("validation_loss_before", "validation_loss_after")
        )
    ):
        raise ValueError("ASC_CUDA_EXPORT_TRAINING_INCOMPLETE")
    raw_files = result.get("files")
    if not isinstance(raw_files, dict):
        raise ValueError("ASC_CUDA_EXPORT_FILES_INVALID")
    files = cast(dict[str, Any], raw_files)
    if set(files) != {"adapter_model.safetensors", "adapter_config.json"}:
        raise ValueError("ASC_CUDA_EXPORT_FILES_INVALID")
    for name, limit in (
        ("adapter_model.safetensors", 4 * 1024**2),
        ("adapter_config.json", 16384),
    ):
        path = directory / name
        if path.stat().st_size > limit or files[name] != {
            "sha256": digest(path),
            "bytes": path.stat().st_size,
        }:
            raise ValueError("ASC_CUDA_EXPORT_DIGEST_OR_SIZE_INVALID")
    config = read(directory / "adapter_config.json", limit=16384)
    if (
        config.get("peft_type") != "LORA"
        or config.get("r") != CUDA_PROFILE["rank"]
        or config.get("lora_alpha") != CUDA_PROFILE["rank"] * CUDA_PROFILE["scale"]
        or config.get("target_modules") is None
        or set(config["target_modules"]) != {"q_proj", "v_proj"}
        or config.get("layers_to_transform") != [32, 33, 34, 35]
        or config.get("layers_pattern") != "layers"
        or config.get("bias") != "none"
        or config.get("lora_dropout") != 0
        or config.get("fan_in_fan_out") is not False
        or any(
            config.get(key)
            for key in (
                "use_dora",
                "use_rslora",
                "lora_bias",
                "modules_to_save",
                "rank_pattern",
                "alpha_pattern",
            )
        )
    ):
        raise ValueError("ASC_CUDA_EXPORT_PROFILE_INVALID")
    np = importlib.import_module("numpy")
    weights = importlib.import_module("safetensors.numpy").load_file(
        str(directory / "adapter_model.safetensors")
    )
    expected: dict[str, tuple[int, int]] = {}
    for layer in range(32, 36):
        for module, output in (("q_proj", 4096), ("v_proj", 1024)):
            name = f"base_model.model.model.layers.{layer}.self_attn.{module}"
            expected[name + ".lora_A.weight"] = (8, 4096)
            expected[name + ".lora_B.weight"] = (output, 8)
    if set(weights) != set(expected):
        raise ValueError("ASC_CUDA_EXPORT_TENSOR_SET_INVALID")
    for name, tensor in weights.items():
        if (
            tensor.shape != expected[name]
            or tensor.dtype not in (np.dtype("float32"), np.dtype("float16"))
            or not np.isfinite(tensor).all()
        ):
            raise ValueError("ASC_CUDA_EXPORT_TENSOR_INVALID")
    return weights


def export(root: Path, request_sha256: str, result_sha256: str) -> dict[str, Any]:
    if any(
        re.fullmatch(r"[0-9a-f]{64}", value) is None
        for value in (request_sha256, result_sha256)
    ):
        raise ValueError("ASC_CUDA_EXPORT_DIGEST_REQUIRED")
    directory = root / "training-jobs" / request_sha256
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ValueError("ASC_CUDA_EXPORT_SYMLINK")
    weights = factors(directory, result_sha256)
    # The image contains only the hash-verified writer from the selected engine.
    engine = SERVICE / "engine"
    package = read(engine / "writer-manifest.json")
    if (
        package.get("owner") != OWNER
        or package.get("revision")
        != read(SERVICE / "model-lock.json")["llama_cpp_revision"]
        or package.get("source_sha256")
        != read(SERVICE / "host-runtime/source-lock.json")["llama_cpp_source_sha256"]
    ):
        raise ValueError("ASC_CUDA_EXPORT_ENGINE_INVALID")
    for name, sha in package["files"].items():
        path = engine / name
        if not path.resolve().is_relative_to(engine.resolve()) or digest(path) != sha:
            raise ValueError("ASC_CUDA_EXPORT_ENGINE_INVALID")
    library = engine / "gguf-py"
    gguf = library_module(library)
    np = importlib.import_module("numpy")
    names = gguf.get_tensor_name_map(gguf.MODEL_ARCH.QWEN3, 36)
    tensors: dict[str, Any] = {}
    for name, tensor in weights.items():
        base, factor, _ = name.removeprefix("base_model.model.").rsplit(".", 2)
        mapped = names.get_name(base + ".weight", try_suffixes=(".weight",))
        if mapped is None:
            raise ValueError("ASC_CUDA_EXPORT_TENSOR_MAPPING_INVALID")
        # PEFT and GGUF both compute (alpha/rank) * B @ A; no transpose.
        tensors[mapped + "." + factor.lower()] = np.ascontiguousarray(
            tensor, dtype=np.float32
        )
    destination = root / "training-exports" / result_sha256
    if (
        destination.parent.is_symlink()
        or destination.is_symlink()
        or destination.exists()
    ):
        raise ValueError("ASC_CUDA_EXPORT_OUTPUT_PRESERVED")
    destination.mkdir(parents=True, mode=0o700)
    write(
        destination / "attempt.json",
        {
            "owner": OWNER,
            "profile": CUDA_PROFILE,
            "request_sha256": request_sha256,
            "training_result_sha256": result_sha256,
            "exporter_sha256": digest(Path(__file__)),
            "quality_admitted": False,
        },
        immutable=True,
    )
    output = destination / "adapter.gguf"
    sha = emit_adapter(library, output, tensors, 16.0, result_sha256)
    report = {
        "owner": OWNER,
        "schema_version": 1,
        "profile": CUDA_PROFILE,
        "training_result_sha256": result_sha256,
        "adapter_sha256": sha,
        "adapter_bytes": output.stat().st_size,
        "tensor_count": len(tensors),
        "format": "GGUF_LORA_F32",
        "lora_alpha": 16.0,
        "llama_cpp_revision": package["revision"],
        "engine_writer_manifest_sha256": digest(engine / "writer-manifest.json"),
        "exporter_sha256": digest(Path(__file__)),
        "gguf_writer_sha256": digest(Path(__file__).with_name("lora_gguf.py")),
        "roundtrip_verified": True,
        "engine_inference_verified": False,
        "holdout_evaluated": False,
        "quality_admitted": False,
    }
    write(destination / "export.json", report, immutable=True)
    return report
