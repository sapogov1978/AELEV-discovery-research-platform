"""Synthetic PEFT factors, not trained 8B weights or an admission report."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from advance_screening import cuda_export, cuda_optimizer
from advance_screening.training_protocol import CUDA_PROFILE, OWNER, encoded

save_file: Callable[[dict[str, Any], str], None] = importlib.import_module(
    "safetensors.numpy"
).save_file


@pytest.fixture
def candidate(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    directory = tmp_path / "training-jobs" / ("a" * 64)
    directory.mkdir(parents=True)
    weights: dict[str, Any] = {}
    random = np.random.default_rng(42)
    for layer in range(32, 36):
        for module, size in (("q_proj", 4096), ("v_proj", 1024)):
            base = f"base_model.model.model.layers.{layer}.self_attn.{module}"
            weights[base + ".lora_A.weight"] = random.normal(0, 0.01, (8, 4096)).astype(
                np.float32
            )
            weights[base + ".lora_B.weight"] = random.normal(0, 0.01, (size, 8)).astype(
                np.float32
            )
    save_file(weights, str(directory / "adapter_model.safetensors"))
    (directory / "adapter_config.json").write_bytes(
        encoded(
            {
                "peft_type": "LORA",
                "r": 8,
                "lora_alpha": 16,
                "target_modules": ["q_proj", "v_proj"],
                "layers_to_transform": [32, 33, 34, 35],
                "layers_pattern": "layers",
                "bias": "none",
                "lora_dropout": 0.0,
                "fan_in_fan_out": False,
                "use_dora": False,
                "use_rslora": False,
            }
        )
    )
    service = cuda_optimizer.SERVICE
    result: dict[str, Any] = {
        "owner": OWNER,
        "profile": CUDA_PROFILE,
        "request_sha256": directory.name,
        "quality_admitted": False,
        "holdout_evaluated": False,
        "training_steps": 2,
        "validation_records": 2,
        "validation_loss_before": 3.0,
        "validation_loss_after": 2.0,
        "dependency_lock_sha256": cuda_optimizer.digest(
            service / "cuda-training-runtime/poetry.lock"
        ),
        "source_lock_sha256": cuda_optimizer.digest(
            service / "training-runtime/source-lock.json"
        ),
        **{
            name
            + "_sha256": cuda_optimizer.digest(service / "src/advance_screening" / file)
            for name, file in (
                ("executor", "cuda_optimizer.py"),
                ("optimizer_input", "optimizer_input.py"),
                ("training_protocol", "training_protocol.py"),
            )
        },
        "files": {
            name: {
                "sha256": cuda_optimizer.digest(directory / name),
                "bytes": (directory / name).stat().st_size,
            }
            for name in ("adapter_config.json", "adapter_model.safetensors")
        },
    }
    return directory, result


def seal(directory: Path, result: dict[str, Any]) -> str:
    payload = encoded(result)
    (directory / "result.json").write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture
def isolated_gguf_imports() -> Iterator[None]:
    # A temporary image must neither reuse nor poison another verified package.
    with patch.dict(sys.modules):
        for name in tuple(sys.modules):
            if name == "gguf" or name.startswith("gguf."):
                del sys.modules[name]
        yield


def test_complete_peft_factor_set_has_no_transpose(
    candidate: tuple[Path, dict[str, Any]],
) -> None:
    directory, result = candidate
    weights = cuda_export.factors(directory, seal(directory, result))
    assert len(weights) == 16
    assert weights[
        "base_model.model.model.layers.32.self_attn.v_proj.lora_B.weight"
    ].shape == (1024, 8)


@pytest.mark.parametrize(
    "change", ["admitted", "holdout", "profile", "dependency", "nonfinite", "file"]
)
def test_invalid_candidate_cannot_be_exported(
    candidate: tuple[Path, dict[str, Any]], change: str
) -> None:
    directory, result = candidate
    if change == "admitted":
        result["quality_admitted"] = True
    elif change == "holdout":
        result["holdout_evaluated"] = True
    elif change == "profile":
        result["profile"] = {}
    elif change == "dependency":
        result["dependency_lock_sha256"] = "0" * 64
    elif change == "nonfinite":
        result["validation_loss_after"] = float("inf")
        payload = json.dumps(result).encode()
        (directory / "result.json").write_bytes(payload)
        with pytest.raises(ValueError, match="TRAINING_INCOMPLETE"):
            cuda_export.factors(directory, hashlib.sha256(payload).hexdigest())
        return
    else:
        (directory / "adapter_model.safetensors").write_bytes(b"modified")
    with pytest.raises(ValueError):
        cuda_export.factors(directory, seal(directory, result))


def test_real_gguf_writer_roundtrip_and_peft_numeric_equivalence(
    candidate: tuple[Path, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_gguf_imports: None,
) -> None:
    library = os.environ.get("AELEV_ASC_TEST_GGUF_LIBRARY")
    if not library:
        pytest.skip("Requires the already verified pinned GGUF library")
    directory, result = candidate
    sha = seal(directory, result)
    source = cuda_optimizer.SERVICE
    service = tmp_path / "image"
    for name in (
        "model-lock.json",
        "host-runtime/source-lock.json",
        "training-runtime/source-lock.json",
        "cuda-training-runtime/poetry.lock",
    ):
        target = service / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    shutil.copytree(Path(library), service / "engine/gguf-py")
    engine = service / "engine"
    manifest = {
        "owner": OWNER,
        "revision": json.loads((source / "model-lock.json").read_text())[
            "llama_cpp_revision"
        ],
        "source_sha256": json.loads(
            (source / "host-runtime/source-lock.json").read_text()
        )["llama_cpp_source_sha256"],
        "files": {
            str(path.relative_to(engine)): cuda_optimizer.digest(path)
            for path in engine.rglob("*")
            if path.is_file()
        },
    }
    (engine / "writer-manifest.json").write_bytes(encoded(manifest))
    monkeypatch.setattr(cuda_export, "SERVICE", service)
    report = cuda_export.export(tmp_path, directory.name, sha)
    assert report["roundtrip_verified"] is True
    assert report["quality_admitted"] is False
    assert report["engine_inference_verified"] is False
    assert report["holdout_evaluated"] is False
    gguf = cuda_export.library_module(engine / "gguf-py")
    reader = gguf.GGUFReader(tmp_path / "training-exports" / sha / "adapter.gguf")
    tensors = {tensor.name: tensor.data for tensor in reader.tensors}
    original = cuda_export.factors(directory, sha)
    x = np.random.default_rng(7).normal(size=(1, 4096)).astype(np.float32)
    for layer in range(32, 36):
        for module, mapped in (("q_proj", "attn_q"), ("v_proj", "attn_v")):
            base = f"base_model.model.model.layers.{layer}.self_attn.{module}"
            expected = (
                2.0
                * (x @ original[base + ".lora_A.weight"].T)
                @ original[base + ".lora_B.weight"].T
            )
            actual = (
                2.0
                * (x @ tensors[f"blk.{layer}.{mapped}.weight.lora_a"].T)
                @ tensors[f"blk.{layer}.{mapped}.weight.lora_b"].T
            )
            np.testing.assert_allclose(actual, expected, atol=1e-6)
    with pytest.raises(ValueError, match="OUTPUT_PRESERVED"):
        cuda_export.export(tmp_path, directory.name, sha)
