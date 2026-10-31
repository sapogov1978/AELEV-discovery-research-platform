"""NVIDIA execution boundaries, without CUDA, model downloads or real labels."""

from __future__ import annotations

import copy
import fcntl
import hashlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening import cuda_optimizer
from advance_screening.optimizer_input import read_request, tokenize_target
from advance_screening.training_protocol import CUDA_PROFILE, PROFILE, encoded


def capsule() -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "quality_admitted": False,
        "profile": copy.deepcopy(CUDA_PROFILE),
        "records": [
            {
                "label_owner": "advance-screening",
                "decision_id": f"synthetic-{index}",
                "site_id": hashlib.sha256(f"site-{index}".encode()).hexdigest(),
                "source_family_id": hashlib.sha256(
                    f"family-{index}".encode()
                ).hexdigest(),
                "split": split,
                "label": label,
                "messages": [
                    {"role": "system", "content": "Synthetic instruction"},
                    {"role": "user", "content": f"Synthetic material {index}"},
                ],
            }
            for index, (split, label) in enumerate(
                [
                    ("TRAIN", "SUBJECT_MATCH"),
                    ("TRAIN", "SUBJECT_MISMATCH"),
                    ("VALIDATION", "SUBJECT_MATCH"),
                    ("VALIDATION", "SUBJECT_MISMATCH"),
                ]
            )
        ],
    }


def validate(value: dict[str, Any]) -> dict[str, Any]:
    payload = encoded(value)
    return read_request(
        payload, hashlib.sha256(payload).hexdigest(), profile=CUDA_PROFILE
    )


def test_cuda_does_not_alias_mlx_quantization() -> None:
    assert CUDA_PROFILE != PROFILE
    assert validate(capsule())["profile"] == CUDA_PROFILE
    with pytest.raises(ValueError, match="REQUEST_INVALID"):
        payload = encoded(capsule())
        read_request(payload, hashlib.sha256(payload).hexdigest())


@pytest.mark.parametrize(
    "field,value",
    [
        ("label_owner", "base-screening"),
        ("split", "HOLDOUT"),
        ("label", "MODEL_ACCEPT"),
        ("label", "TECHNICAL_ERROR"),
    ],
)
def test_only_own_binary_train_and_validation_are_accepted(
    field: str, value: str
) -> None:
    request = capsule()
    request["records"][0][field] = value
    with pytest.raises(ValueError):
        validate(request)


@pytest.mark.parametrize("key", ["site_id", "source_family_id", "decision_id"])
def test_leaks_and_duplicate_labels_fail_before_accelerator_import(key: str) -> None:
    request = capsule()
    request["records"][2][key] = request["records"][0][key]
    with pytest.raises(ValueError):
        validate(request)


def test_pinned_source_inventory_is_the_existing_canonical_one() -> None:
    manifest = cuda_optimizer.source_manifest()
    assert manifest["repository"] == "Qwen/Qwen3-8B"
    assert len(manifest["files"]) == 12


def test_cuda_dependencies_pin_the_approved_security_release() -> None:
    root = cuda_optimizer.SERVICE / "cuda-training-runtime"
    manifest = tomllib.loads((root / "pyproject.toml").read_text())
    dependencies = manifest["tool"]["poetry"]["dependencies"]
    assert dependencies["torch"]["url"] == (
        "https://download.pytorch.org/whl/cu130/"
        "torch-2.13.0%2Bcu130-cp313-cp313-manylinux_2_28_x86_64.whl"
    )
    assert dependencies["setuptools"] == "84.1.0"
    assert dependencies["torch"]["markers"] == (
        "sys_platform == 'linux' and platform_machine == 'x86_64'"
    )
    packages = tomllib.loads((root / "poetry.lock").read_text())["package"]
    torch = [package for package in packages if package["name"] == "torch"]
    assert torch and all(
        package["version"].split("+")[0] == "2.13.0" for package in torch
    )
    assert any(package["version"] == "2.13.0+cu130" for package in torch)
    assert {
        package["version"] for package in packages if package["name"] == "setuptools"
    } == {"84.1.0"}


def test_cuda_check_does_not_fall_back_to_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    torch = Mock()
    monkeypatch.setattr(cuda_optimizer.platform, "system", lambda: "Linux")
    monkeypatch.setattr(cuda_optimizer.platform, "machine", lambda: "x86_64")
    torch.cuda.is_available.return_value = False
    with pytest.raises(ValueError, match="DEVICE_UNSUPPORTED"):
        cuda_optimizer.require_cuda(torch)
    torch.cuda.is_available.return_value = True
    torch.cuda.device_count.return_value = 1
    torch.cuda.get_device_capability.return_value = (8, 6)
    torch.cuda.is_bf16_supported.return_value = True
    torch.cuda.mem_get_info.return_value = (7 * 1024**3, 12 * 1024**3)
    with pytest.raises(ValueError, match="MEMORY_UNAVAILABLE"):
        cuda_optimizer.require_cuda(torch)
    torch.cuda.mem_get_info.return_value = (12 * 1024**3, 16 * 1024**3)
    cuda_optimizer.require_cuda(torch)
    torch.cuda.device_count.return_value = 3
    with pytest.raises(ValueError, match="DEVICE_UNSUPPORTED"):
        cuda_optimizer.require_cuda(torch)


def test_invalid_request_cannot_reach_source_or_gpu(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = tmp_path / "request.json"
    request.write_bytes(encoded(capsule()))
    source = Mock(side_effect=AssertionError("must validate first"))
    monkeypatch.setattr(cuda_optimizer, "verified_source", source)
    with pytest.raises(ValueError, match="DIGEST_OR_SIZE"):
        cuda_optimizer.train(tmp_path, request, "0" * 64)
    source.assert_not_called()


def test_existing_training_output_is_preserved_before_model_loading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = encoded(capsule())
    sha = hashlib.sha256(payload).hexdigest()
    request = tmp_path / "request.json"
    request.write_bytes(payload)
    destination = tmp_path / "training-jobs" / sha
    destination.mkdir(parents=True)
    (destination / "partial").write_bytes(b"keep owned interrupted bytes")
    source = Mock(side_effect=AssertionError("must preserve first"))
    monkeypatch.setattr(cuda_optimizer, "verified_source", source)
    with pytest.raises(ValueError, match="OUTPUT_PRESERVED"):
        cuda_optimizer.train(tmp_path, request, sha)
    source.assert_not_called()
    assert (destination / "partial").read_bytes() == b"keep owned interrupted bytes"


def test_shared_token_boundary_has_no_score_or_hidden_truncation() -> None:
    tokenizer = Mock()
    tokenizer.apply_chat_template.return_value = "prefix"

    def encode(text: str, **_: Any) -> list[int]:
        if text == "true":
            return [3]
        if text == "false":
            return [4]
        return [1, 2, 3] if text.endswith("true") else [1, 2]

    tokenizer.encode.side_effect = encode
    tokens, position = tokenize_target(
        tokenizer, capsule()["records"][0], profile=CUDA_PROFILE
    )
    assert tokens == [1, 2, 3] and position == 2
    assert tokenizer.apply_chat_template.call_args.kwargs["enable_thinking"] is False


def test_training_uses_the_actual_nested_inference_lock(tmp_path: Path) -> None:
    root = tmp_path / "compute"
    (root / "runtime").mkdir(parents=True)
    for directory in (root, root / "runtime"):
        (directory / "owner.json").write_bytes(encoded({"owner": "advance-screening"}))
    with (root / "runtime/runtime.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "advance_screening.cuda_optimizer",
                "check",
                "--root",
                str(root),
            ],
            env={**os.environ, "PYTHONPATH": str(cuda_optimizer.SERVICE / "src")},
            capture_output=True,
            text=True,
            timeout=20,
        )
    assert result.returncode == 1
    assert "ASC_CUDA_TRAINING_INFERENCE_ACTIVE" in result.stderr
    assert not (root / "runtime.lock").exists()


def test_supervisor_can_handoff_only_the_exact_held_lock(tmp_path: Path) -> None:
    root = tmp_path / "compute"
    (root / "runtime").mkdir(parents=True)
    for directory in (root, root / "runtime"):
        (directory / "owner.json").write_bytes(encoded({"owner": "advance-screening"}))
    with (
        (root / "runtime/runtime.lock").open("a+") as lock,
        (tmp_path / "unrelated.lock").open("a+") as other,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for descriptor, expected in (
            (lock.fileno(), "EXPORT_DIGEST_REQUIRED"),
            (other.fileno(), "LOCK_HANDOFF_INVALID"),
        ):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "advance_screening.cuda_optimizer",
                    "export",
                    "--root",
                    str(root),
                    "--runtime-lock-fd",
                    str(descriptor),
                ],
                env={**os.environ, "PYTHONPATH": str(cuda_optimizer.SERVICE / "src")},
                pass_fds=(descriptor,),
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert result.returncode == 1
            assert expected in result.stderr
