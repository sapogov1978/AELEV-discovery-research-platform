"""Bounded NVIDIA QLoRA execution, without deployment or quality-admission rights."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import importlib
import json
import logging
import math
import os
import platform
import re
import time
from pathlib import Path
from typing import Any, cast

from .optimizer_input import read_request, tokenize_target
from .training_protocol import CUDA_PROFILE, MAX_PLAN_BYTES, OWNER, read, write

LOG = logging.getLogger(__name__)
SERVICE = Path(__file__).resolve().parents[2]


def digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("ASC_CUDA_ARTIFACT_INVALID")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_manifest(service: Path = SERVICE) -> dict[str, Any]:
    """Use the same immutable source inventory as MLX, never a second model lock."""
    manifest = read(service / "training-runtime/source-lock.json")
    canonical = read(service / "model-lock.json")["learning_policy"]
    if (
        manifest.get("owner") != OWNER
        or manifest.get("schema_version") != 1
        or manifest.get("base_lock_sha256") != digest(service / "model-lock.json")
        or manifest.get("repository") != canonical["base_repository"]
        or manifest.get("revision") != canonical["base_revision"]
    ):
        raise ValueError("ASC_CUDA_SOURCE_PROVENANCE_INVALID")
    names: set[str] = set()
    raw_rows = manifest.get("files")
    if not isinstance(raw_rows, list):
        raise ValueError("ASC_CUDA_SOURCE_INVENTORY_INVALID")
    rows = cast(list[Any], raw_rows)
    if not 1 <= len(rows) <= 32:
        raise ValueError("ASC_CUDA_SOURCE_INVENTORY_INVALID")
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError("ASC_CUDA_SOURCE_INVENTORY_INVALID")
        row = cast(dict[str, Any], item)
        name = row.get("file")
        if (
            not isinstance(name, str)
            or name in {"", ".", ".."}
            or Path(name).name != name
            or name in names
            or type(row.get("bytes")) is not int
            or not 0 < row["bytes"] <= 5 * 1024**3
            or re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", "")) is None
        ):
            raise ValueError("ASC_CUDA_SOURCE_INVENTORY_INVALID")
        names.add(name)
    return manifest


def verified_source(root: Path, *, fetch: bool = False) -> Path:
    manifest = source_manifest()
    directory = root / "training-source"
    if directory.is_symlink():
        raise ValueError("ASC_CUDA_SOURCE_SYMLINK")
    if fetch:
        directory.mkdir(mode=0o700, exist_ok=True)
    for row in manifest["files"]:
        target = directory / row["file"]
        if target.is_symlink():
            raise ValueError("ASC_CUDA_SOURCE_SYMLINK")
        if not target.exists() and fetch:
            hub = importlib.import_module("huggingface_hub")
            hub.hf_hub_download(
                manifest["repository"],
                row["file"],
                revision=manifest["revision"],
                local_dir=directory,
                token=False,
            )
        if target.stat().st_size != row["bytes"] or digest(target) != row["sha256"]:
            raise ValueError("ASC_CUDA_SOURCE_DIGEST_MISMATCH")
    return directory


def require_cuda(torch: Any) -> None:
    """No silent CPU fallback, automatic device fan-out or driver installation."""
    if (
        platform.system() != "Linux"
        or platform.machine() != "x86_64"
        or not torch.cuda.is_available()
        or torch.cuda.device_count() != 1
        or torch.cuda.get_device_capability(0)[0] < 8
        or not torch.cuda.is_bf16_supported()
    ):
        raise ValueError("ASC_CUDA_TRAINING_DEVICE_UNSUPPORTED")
    if torch.cuda.mem_get_info(0)[0] < 8 * 1024**3:
        raise ValueError("ASC_CUDA_TRAINING_MEMORY_UNAVAILABLE")


def adapted_model(base: Any, peft: Any) -> Any:
    """Freeze the base and change only the selected attention projections."""
    count = base.config.num_hidden_layers
    if count < CUDA_PROFILE["last_layers"]:
        raise ValueError("ASC_CUDA_TRAINING_LAYER_COUNT_INVALID")
    base.config.use_cache = False
    base = peft.prepare_model_for_kbit_training(
        base,
        use_gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
    )
    return peft.get_peft_model(
        base,
        peft.LoraConfig(
            task_type="CAUSAL_LM",
            r=CUDA_PROFILE["rank"],
            lora_alpha=int(CUDA_PROFILE["rank"] * CUDA_PROFILE["scale"]),
            lora_dropout=0.0,
            bias="none",
            target_modules=[name.rsplit(".", 1)[1] for name in CUDA_PROFILE["modules"]],
            layers_to_transform=list(range(count - CUDA_PROFILE["last_layers"], count)),
            layers_pattern="layers",
        ),
    )


def boolean_loss(torch: Any, logits: Any, target: int, opposite: int) -> Any:
    """Smooth only the binary literal; never manufacture a confidence target."""
    probabilities = torch.nn.functional.log_softmax(logits.float(), dim=-1)
    return -(
        CUDA_PROFILE["selected_class_target"] * probabilities[..., target]
        + CUDA_PROFILE["opposite_class_target"] * probabilities[..., opposite]
    ).mean()


def optimize(
    model: Any,
    tokenizer: Any,
    rows: list[dict[str, Any]],
    torch: Any,
) -> dict[str, Any]:
    """One deterministic TRAIN pass; VALIDATION receives no gradient updates."""
    prepared = [
        (row, tokenize_target(tokenizer, row, profile=CUDA_PROFILE)[0]) for row in rows
    ]
    train = [tokens for row, tokens in prepared if row["split"] == "TRAIN"]
    valid = [tokens for row, tokens in prepared if row["split"] == "VALIDATION"]
    true_token = tokenizer.encode("true", add_special_tokens=False)[0]
    false_token = tokenizer.encode("false", add_special_tokens=False)[0]
    device = next(model.parameters()).device

    def loss(tokens: list[int]) -> Any:
        inputs = torch.tensor([tokens[:-1]], dtype=torch.long, device=device)
        logits = model(input_ids=inputs, use_cache=False, logits_to_keep=1).logits[
            :, -1
        ]
        other = false_token if tokens[-1] == true_token else true_token
        return boolean_loss(torch, logits, tokens[-1], other)

    def evaluate() -> float:
        model.eval()
        with torch.no_grad():
            values = [float(loss(tokens).item()) for tokens in valid]
        model.train()
        result = sum(values) / len(values)
        if not math.isfinite(result):
            raise ValueError("ASC_CUDA_NONFINITE_VALIDATION_LOSS")
        return result

    optimizer = torch.optim.AdamW(
        [value for value in model.parameters() if value.requires_grad],
        lr=CUDA_PROFILE["learning_rate"],
        weight_decay=0.0,
    )
    started = time.monotonic()
    before = evaluate()
    for step, tokens in enumerate(train, start=1):
        if time.monotonic() - started > 6 * 3600:
            raise ValueError("ASC_CUDA_TRAINING_DEADLINE_EXCEEDED")
        optimizer.zero_grad(set_to_none=True)
        value = loss(tokens)
        if not bool(torch.isfinite(value).item()):
            raise ValueError("ASC_CUDA_NONFINITE_TRAINING_LOSS")
        value.backward()
        norm = torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.requires_grad],
            max_norm=1.0,
            error_if_nonfinite=True,
        )
        optimizer.step()
        LOG.info(
            json.dumps(
                {
                    "event": "cuda_training_step",
                    "step": step,
                    "steps": len(train),
                    "gradient_norm": float(norm),
                }
            )
        )
    return {
        "training_steps": len(train),
        "validation_records": len(valid),
        "validation_loss_before": before,
        "validation_loss_after": evaluate(),
        "elapsed_seconds": time.monotonic() - started,
    }


def train(root: Path, request: Path, expected_sha256: str) -> Path:
    if (
        request.is_symlink()
        or not request.is_file()
        or not 0 < request.stat().st_size <= MAX_PLAN_BYTES
    ):
        raise ValueError("ASC_CUDA_REQUEST_INVALID")
    with request.open("rb") as stream:
        payload = stream.read(MAX_PLAN_BYTES + 1)
    capsule = read_request(
        payload,
        expected_sha256,
        profile=CUDA_PROFILE,
    )
    destination = root / "training-jobs" / expected_sha256
    if (
        destination.parent.is_symlink()
        or destination.exists()
        or destination.is_symlink()
    ):
        raise ValueError("ASC_CUDA_TRAINING_OUTPUT_PRESERVED")
    # Verification and capsule checks happen before importing GPU libraries.
    source = verified_source(root)
    torch = importlib.import_module("torch")
    require_cuda(torch)
    torch.manual_seed(CUDA_PROFILE["seed"])
    transformers = importlib.import_module("transformers")
    peft = importlib.import_module("peft")
    tokenizer = transformers.AutoTokenizer.from_pretrained(
        source,
        local_files_only=True,
        trust_remote_code=False,
    )
    base = transformers.AutoModelForCausalLM.from_pretrained(
        source,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        dtype=torch.bfloat16,
        device_map={"": 0},
        quantization_config=transformers.BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        ),
    )
    model = adapted_model(base, peft)
    destination.parent.mkdir(mode=0o700, exist_ok=True)
    destination.mkdir(mode=0o700)
    write(
        destination / "attempt.json",
        {
            "owner": OWNER,
            "request_sha256": expected_sha256,
            "profile": CUDA_PROFILE,
            "quality_admitted": False,
        },
        immutable=True,
    )
    metrics = optimize(model, tokenizer, capsule["records"], torch)
    tensors = peft.get_peft_model_state_dict(model)
    if not tensors or not all(bool(torch.isfinite(t).all()) for t in tensors.values()):
        raise ValueError("ASC_CUDA_ADAPTER_NONFINITE")
    model.save_pretrained(destination, safe_serialization=True)
    files = {}
    for name in ("adapter_model.safetensors", "adapter_config.json"):
        path = destination / name
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())
        files[name] = {"sha256": digest(path), "bytes": path.stat().st_size}
    write(
        destination / "result.json",
        {
            "owner": OWNER,
            "schema_version": 1,
            "profile": CUDA_PROFILE,
            "request_sha256": expected_sha256,
            "files": files,
            **metrics,
            "source_lock_sha256": digest(SERVICE / "training-runtime/source-lock.json"),
            "dependency_lock_sha256": digest(
                SERVICE / "cuda-training-runtime/poetry.lock"
            ),
            "executor_sha256": digest(Path(__file__)),
            "optimizer_input_sha256": digest(
                Path(__file__).with_name("optimizer_input.py")
            ),
            "training_protocol_sha256": digest(
                Path(__file__).with_name("training_protocol.py")
            ),
            "quality_admitted": False,
            "holdout_evaluated": False,
        },
        immutable=True,
    )
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch", "train", "check", "export"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--request-sha256")
    parser.add_argument("--result-sha256")
    parser.add_argument("--runtime-lock-fd", type=int)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    root = args.root.resolve(strict=True)
    owner = read(root / "owner.json")
    if owner.get("owner") != OWNER:
        raise ValueError("ASC_CUDA_TRAINING_ROOT_INVALID")
    # This executable has no right to stop an active inference process.
    runtime = root / "runtime"
    if runtime.is_symlink() or read(runtime / "owner.json").get("owner") != OWNER:
        raise ValueError("ASC_CUDA_TRAINING_RUNTIME_INVALID")
    path = runtime / "runtime.lock"
    if path.is_symlink():
        raise ValueError("ASC_CUDA_TRAINING_LOCK_INVALID")
    inherited = args.runtime_lock_fd
    if inherited is not None:
        held = os.fstat(inherited)
        expected = path.stat()
        if (held.st_dev, held.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError("ASC_CUDA_TRAINING_LOCK_HANDOFF_INVALID")
    with (
        path.open("a+") if inherited is None else contextlib.nullcontext(inherited)
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ASC_CUDA_TRAINING_INFERENCE_ACTIVE") from None
        if args.action == "fetch":
            verified_source(root, fetch=True)
        elif args.action == "check":
            require_cuda(importlib.import_module("torch"))
        elif args.action == "export":
            from .cuda_export import export

            if any(
                re.fullmatch(r"[0-9a-f]{64}", value or "") is None
                for value in (args.request_sha256, args.result_sha256)
            ):
                raise ValueError("ASC_CUDA_EXPORT_DIGEST_REQUIRED")
            export(root, args.request_sha256, args.result_sha256)
        elif (
            args.request is None
            or re.fullmatch(r"[0-9a-f]{64}", args.request_sha256 or "") is None
        ):
            raise ValueError("ASC_CUDA_REQUEST_REQUIRED")
        else:
            train(root, args.request, args.request_sha256)
    LOG.info(
        json.dumps({"event": "cuda_training_action_completed", "action": args.action})
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, ImportError) as error:
        code = str(error)
        if type(error).__name__ == "OutOfMemoryError":
            code = "ASC_CUDA_TRAINING_OUT_OF_MEMORY"
        if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None:
            code = "ASC_CUDA_TRAINING_EXECUTION_FAILED"
        LOG.error(json.dumps({"event": "cuda_training_action_failed", "reason": code}))
        raise SystemExit(1) from None
