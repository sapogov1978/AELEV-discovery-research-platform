"""Supervised CUDA child from a pinned, separate owner training environment."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_hardware as hardware

PACKAGE = Path("/opt/aelev/cuda-training-package")


def available() -> bool:
    """A plain compute image never advertises a trainer it does not contain."""
    if not (PACKAGE / ".venv/bin/python").is_file():
        return False
    owner = PACKAGE / "model-lock.json"
    outer = Path(__file__).resolve().parents[1] / "model-lock.json"
    if artifacts.digest(owner) != artifacts.digest(outer):
        raise ValueError("ASC_CUDA_TRAINING_PACKAGE_MODEL_MISMATCH")
    for name in ("training_protocol.py", "optimizer_input.py"):
        inner = PACKAGE / "src/advance_screening" / name
        source = Path(__file__).resolve().parents[1] / "src/advance_screening" / name
        if artifacts.digest(inner) != artifacts.digest(source):
            raise ValueError("ASC_CUDA_TRAINING_PACKAGE_PROTOCOL_MISMATCH")
    return True


def safe_reason(log: Path, offset: int, fallback: str) -> str:
    with log.open("rb") as stream:
        stream.seek(max(offset, log.stat().st_size - 65536))
        raw = stream.read(65536)
    for line in reversed(raw.splitlines()):
        try:
            value = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        reason = (
            cast(dict[str, Any], value).get("reason")
            if isinstance(value, dict)
            else None
        )
        if isinstance(reason, str) and re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", reason):
            return reason
    return fallback


def invoke(
    runtime: Path,
    action: str,
    extra: list[str],
    stop: threading.Event,
    runtime_lock_fd: int,
) -> None:
    if not available():
        raise ValueError("ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED")
    config = json.loads((runtime / "config.json").read_bytes())
    env = artifacts.child_environment()
    env.update(
        PYTHONPATH=str(PACKAGE / "src"),
        PYTHONNOUSERSITE="1",
        HF_HOME=str(runtime.parent / "hub-cache"),
        HF_HUB_DISABLE_TELEMETRY="1",
        CUDA_VISIBLE_DEVICES=",".join(config["selection"]["devices"]),
        TOKENIZERS_PARALLELISM="false",
    )
    command = [
        str(PACKAGE / ".venv/bin/python"),
        "-m",
        "advance_screening.cuda_optimizer",
        action,
        "--root",
        str(runtime.parent),
        "--runtime-lock-fd",
        str(runtime_lock_fd),
        *extra,
    ]
    log = runtime / "learning/cuda-computation.log"
    if log.is_symlink():
        raise ValueError("ASC_CUDA_TRAINING_LOG_INVALID")
    with log.open("ab") as stream:
        artifacts.private(log)
        offset = stream.tell()
        child = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            pass_fds=(runtime_lock_fd,),
        )
        started = time.monotonic()
        try:
            while child.poll() is None:
                if stop.wait(2):
                    raise ValueError("ASC_CUDA_TRAINING_INTERRUPTED")
                if not hardware.memory_safe(config["host"], 256 * 1024**2):
                    raise ValueError("ASC_CUDA_TRAINING_MEMORY_UNAVAILABLE")
                if (
                    action == "train"
                    and hardware.cuda_device_bytes(config["selection"]["devices"])
                    > 16 * 1024**3
                ):
                    raise ValueError("ASC_CUDA_TRAINING_GPU_BUDGET_EXCEEDED")
                if time.monotonic() - started > 6 * 3600:
                    raise ValueError("ASC_CUDA_TRAINING_DEADLINE_EXCEEDED")
            if child.returncode != 0:
                raise ValueError(
                    safe_reason(
                        log,
                        offset,
                        (
                            "ASC_CUDA_SOURCE_FETCH_FAILED"
                            if action == "fetch"
                            else "ASC_CUDA_TRAINING_EXECUTION_FAILED"
                        ),
                    )
                )
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)


def preserve_partial(root: Path, destination: Path, expected: dict[str, Any]) -> None:
    if destination.is_symlink() or destination.parent.is_symlink():
        raise ValueError("ASC_CUDA_TRAINING_PARTIAL_INVALID")
    if not destination.exists():
        return
    marker = destination / "attempt.json"
    if (
        marker.is_symlink()
        or not marker.is_file()
        or marker.stat().st_size > 65536
        or json.loads(marker.read_bytes()) != expected
    ):
        raise ValueError("ASC_CUDA_TRAINING_UNKNOWN_PARTIAL_PRESERVED")
    history = root / "training-interrupted"
    if history.is_symlink():
        raise ValueError("ASC_CUDA_TRAINING_PARTIAL_INVALID")
    history.mkdir(exist_ok=True, mode=0o700)
    destination.rename(history / (destination.name + "." + str(uuid.uuid4())))
    for parent in (history, destination.parent):
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def candidate(
    runtime: Path,
    plan: dict[str, Any],
    capsule_path: Path,
    stop: threading.Event,
    runtime_lock_fd: int | None,
) -> Path:
    if runtime_lock_fd is None:
        raise ValueError("ASC_CUDA_TRAINING_LOCK_HANDOFF_REQUIRED")
    if not available():
        raise ValueError("ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED")
    root = runtime.parent
    sha = artifacts.digest(capsule_path)
    adapter = root / "training-jobs" / sha
    if adapter.is_symlink() or adapter.parent.is_symlink():
        raise ValueError("ASC_CUDA_TRAINING_PARTIAL_INVALID")
    if not (adapter / "result.json").is_file():
        preserve_partial(
            root,
            adapter,
            {
                "owner": "advance-screening",
                "request_sha256": sha,
                "profile": plan["profile"],
                "quality_admitted": False,
            },
        )
        invoke(runtime, "fetch", [], stop, runtime_lock_fd)
        invoke(
            runtime,
            "train",
            ["--request", str(capsule_path), "--request-sha256", sha],
            stop,
            runtime_lock_fd,
        )
    result_sha = artifacts.digest(adapter / "result.json")
    destination = root / "training-exports" / result_sha
    report_path = destination / "export.json"
    if (
        destination.is_symlink()
        or destination.parent.is_symlink()
        or report_path.is_symlink()
    ):
        raise ValueError("ASC_CUDA_EXPORT_SYMLINK")
    if not report_path.exists():
        preserve_partial(
            root,
            destination,
            {
                "owner": "advance-screening",
                "profile": plan["profile"],
                "request_sha256": sha,
                "training_result_sha256": result_sha,
                "exporter_sha256": artifacts.digest(
                    PACKAGE / "src/advance_screening/cuda_export.py"
                ),
                "quality_admitted": False,
            },
        )
        invoke(
            runtime,
            "export",
            ["--request-sha256", sha, "--result-sha256", result_sha],
            stop,
            runtime_lock_fd,
        )
    if report_path.stat().st_size > 65536:
        raise ValueError("ASC_CUDA_EXPORT_PROVENANCE_INVALID")
    report = json.loads(report_path.read_bytes())
    output = destination / "adapter.gguf"
    if output.is_symlink():
        raise ValueError("ASC_CUDA_EXPORT_SYMLINK")
    if (
        report.get("owner") != "advance-screening"
        or report.get("profile") != plan["profile"]
        or report.get("training_result_sha256") != result_sha
        or report.get("adapter_sha256") != artifacts.digest(output)
        or report.get("adapter_bytes") != output.stat().st_size
        or report.get("quality_admitted") is not False
        or report.get("holdout_evaluated") is not False
        or report.get("engine_inference_verified") is not False
        or report.get("roundtrip_verified") is not True
        or report.get("exporter_sha256")
        != artifacts.digest(PACKAGE / "src/advance_screening/cuda_export.py")
        or report.get("gguf_writer_sha256")
        != artifacts.digest(PACKAGE / "src/advance_screening/lora_gguf.py")
    ):
        raise ValueError("ASC_CUDA_EXPORT_PROVENANCE_INVALID")
    return output
