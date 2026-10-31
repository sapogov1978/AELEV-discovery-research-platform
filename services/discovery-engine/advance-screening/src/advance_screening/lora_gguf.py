"""Common F32 adapter serialization; no optimizer, model loading or admission."""

from __future__ import annotations

import hashlib
import importlib
import math
import os
import sys
from pathlib import Path
from typing import Any


def library_module(library: Path) -> Any:
    sys.path.insert(0, str(library))
    try:
        module = importlib.import_module("gguf")
        location = module.__file__
        if location is None or not Path(location).resolve().is_relative_to(
            library.resolve()
        ):
            raise ValueError("ASC_LORA_EXPORT_FOREIGN_GGUF_LIBRARY")
        return module
    finally:
        sys.path.remove(str(library))


def emit_adapter(
    library: Path,
    output: Path,
    tensors: dict[str, Any],
    alpha: float,
    training_result_sha256: str,
) -> str:
    """Read back actual emitted tensors and metadata before reporting success."""
    import numpy as np

    if not tensors or not math.isfinite(alpha) or alpha <= 0:
        raise ValueError("ASC_LORA_EXPORT_TENSORS_OR_SCALE_INVALID")
    if output.exists() or output.is_symlink():
        raise ValueError("ASC_LORA_EXPORT_OUTPUT_PRESERVED")
    gguf = library_module(library)
    writer = gguf.GGUFWriter(output, "qwen3")
    try:
        writer.add_type(gguf.GGUFType.ADAPTER)
        writer.add_string(gguf.Keys.Adapter.TYPE, "lora")
        writer.add_float32(gguf.Keys.Adapter.LORA_ALPHA, alpha)
        writer.add_file_type(gguf.LlamaFileType.ALL_F32)
        writer.add_name("Advance Screening Qwen3-8B LoRA candidate")
        writer.add_string("aelev.owner", "advance-screening")
        writer.add_string("aelev.training_result_sha256", training_result_sha256)
        for name, value in tensors.items():
            writer.add_tensor(name, value)
        writer.write_header_to_file()
        writer.write_kv_data_to_file()
        writer.write_tensors_to_file()
    finally:
        writer.close()
    output.chmod(0o600)
    with output.open("r+b") as stream:
        os.fsync(stream.fileno())
    reader = gguf.GGUFReader(output)
    if any(
        reader.fields[name].contents() != expected
        for name, expected in (
            ("general.architecture", "qwen3"),
            ("general.type", "adapter"),
            ("adapter.type", "lora"),
            ("adapter.lora.alpha", alpha),
            ("aelev.owner", "advance-screening"),
            ("aelev.training_result_sha256", training_result_sha256),
        )
    ):
        raise ValueError("ASC_LORA_EXPORT_METADATA_READBACK_MISMATCH")
    decoded = {tensor.name: tensor.data for tensor in reader.tensors}
    if set(decoded) != set(tensors) or any(
        not np.array_equal(decoded[name], value) for name, value in tensors.items()
    ):
        raise ValueError("ASC_LORA_EXPORT_READBACK_MISMATCH")
    with output.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
