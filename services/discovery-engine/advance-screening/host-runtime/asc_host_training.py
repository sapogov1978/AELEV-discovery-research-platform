"""Owned native MLX environment and immutable training-source preparation."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_hardware as hardware

HERE = Path(__file__).resolve().parent
MANIFEST = (
    HERE / "training-runtime"
    if (HERE / "training-runtime/pyproject.toml").is_file()
    else HERE.parent / "training-runtime"
)
BASE_LOCK = (
    HERE / "model-lock.json"
    if (HERE / "model-lock.json").is_file()
    else HERE.parent / "model-lock.json"
)
sys.path.insert(
    0, str(HERE / "src" if (HERE / "src").is_dir() else HERE.parent / "src")
)
from advance_screening.training_protocol import PROFILE  # noqa: E402


def quantized_base(root: Path) -> Path:
    identity = {
        "owner": "advance-screening",
        "profile": PROFILE,
        "source_lock_sha256": artifacts.digest(MANIFEST / "source-lock.json"),
        "dependency_lock_sha256": artifacts.digest(MANIFEST / "poetry.lock"),
        "executor_sha256": artifacts.digest(MANIFEST / "asc_mlx_runner.py"),
        "input_contract_sha256": artifacts.digest(MANIFEST / "asc_mlx_contract.py"),
        "optimizer_input_sha256": artifacts.digest(
            (HERE / "src" if (HERE / "src").is_dir() else HERE.parent / "src")
            / "advance_screening/optimizer_input.py"
        ),
        "training_protocol_sha256": artifacts.digest(
            (HERE / "src" if (HERE / "src").is_dir() else HERE.parent / "src")
            / "advance_screening/training_protocol.py"
        ),
    }
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return root / "quantized" / key


def prepare_destination(root: Path, destination: Path, action: str) -> None:
    """Preserve only a proven owned partial attempt; never replace a release."""
    kinds = {
        "prepare": ("quantized", "asc-inventory.json"),
        "train": ("jobs", "result.json"),
        "export": ("exports", "export.json"),
    }
    folder, complete = kinds[action]
    marker = destination.with_name(destination.name + ".attempt.json")
    expected = {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": action,
        "key": destination.name,
        "base_key": quantized_base(root).name,
    }
    invalid = "ASC_MLX_OUTPUT_PRESERVED_INSPECT_BEFORE_RETRY"
    if (
        destination.parent != root / folder
        or re.fullmatch(r"[0-9a-f]{64}", destination.name) is None
        or destination.parent.is_symlink()
        or destination.is_symlink()
        or marker.is_symlink()
        or (destination / complete).exists()
    ):
        raise ValueError(invalid)
    if marker.exists():
        try:
            if not marker.is_file() or marker.stat().st_size > 4096:
                raise ValueError(invalid)
            if json.loads(marker.read_bytes()) != expected:
                raise ValueError(invalid)
        except (OSError, ValueError):
            raise ValueError(invalid) from None
    elif destination.exists():
        raise ValueError(invalid)
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(invalid)
        archive = artifacts.owner_root(root / "interrupted")
        target = archive / (action + "-" + destination.name + "-" + uuid.uuid4().hex)
        if target.exists() or target.with_suffix(".attempt.json").exists():
            raise ValueError(invalid)
        destination.rename(target)
        marker.rename(target.with_suffix(".attempt.json"))
        event("mlx_partial_attempt_preserved", action=action, artifact=target.name)
    artifacts.save(marker, expected)


def event(name: str, **fields: Any) -> None:
    sys.stdout.write(json.dumps({"event": name, **fields}, sort_keys=True) + "\n")
    sys.stdout.flush()


def source_manifest() -> dict[str, Any]:
    manifest = json.loads((MANIFEST / "source-lock.json").read_text())
    base = json.loads(BASE_LOCK.read_text())["learning_policy"]
    if (
        manifest.get("owner") != "advance-screening"
        or manifest.get("schema_version") != 1
        or manifest.get("base_lock_sha256") != artifacts.digest(BASE_LOCK)
        or manifest.get("repository") != base["base_repository"]
        or manifest.get("revision") != base["base_revision"]
        or not 1 <= len(manifest.get("files", [])) <= 32
    ):
        raise ValueError("ASC_MLX_SOURCE_PROVENANCE_INVALID")
    names: set[str] = set()
    for row in manifest["files"]:
        if (
            not isinstance(row.get("file"), str)
            or Path(row["file"]).name != row["file"]
            or row["file"] in {"", ".", ".."}
            or row["file"] in names
            or not 0 < row.get("bytes", 0) <= 5 * 1024**3
            or re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", "")) is None
        ):
            raise ValueError("ASC_MLX_SOURCE_FILE_INVALID")
        names.add(row["file"])
    return manifest


def require_metal() -> dict[str, Any]:
    if sys.version_info[:2] != (3, 13):
        raise ValueError("ASC_MLX_PYTHON_313_REQUIRED")
    host = hardware.inspect()
    if (
        host["system"] != "Darwin"
        or hardware.select_backend(host)["backend"] != "metal"
    ):
        raise ValueError("ASC_MLX_APPLE_SILICON_REQUIRED")
    return host


def environment(root: Path, executable: Path) -> dict[str, str]:
    env = artifacts.child_environment()
    env.update(
        VIRTUAL_ENV=str(executable.parent.parent),
        PATH=str(executable.parent) + os.pathsep + env.get("PATH", ""),
        PYTHONNOUSERSITE="1",
        HF_HOME=str(root / "hf-cache"),
        TOKENIZERS_PARALLELISM="false",
    )
    return env


def install(root: Path) -> dict[str, Any]:
    """Use one immutable lock-scoped venv, without changing system packages."""
    require_metal()
    root = artifacts.owner_root(root)
    source_manifest()
    lock = artifacts.digest(MANIFEST / "poetry.lock")
    executable = root / "envs" / lock / "bin/python"
    with artifacts.instance_lock(root, "training-install"):
        if not executable.exists():
            executable.parent.parent.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [sys.executable, "-m", "venv", str(executable.parent.parent)],
                env=artifacts.child_environment(),
                check=True,
            )
        # venv's interpreter is normally a symlink to the approved Python.
        if (
            executable.is_symlink()
            and executable.resolve() != Path(sys.executable).resolve()
        ):
            raise ValueError("ASC_MLX_FOREIGN_INTERPRETER")
        poetry = shutil.which("poetry")
        if poetry is None:
            raise ValueError("ASC_MLX_POETRY_221_REQUIRED")
        version = subprocess.run(
            [poetry, "--version"], check=True, capture_output=True, text=True
        ).stdout.strip()
        if version != "Poetry (version 2.2.1)":
            raise ValueError("ASC_MLX_POETRY_221_REQUIRED")
        env = environment(root, executable)
        env.update(POETRY_VIRTUALENVS_CREATE="false", POETRY_NO_INTERACTION="1")
        subprocess.run(
            [poetry, "sync", "--only", "main", "--no-root", "--no-interaction"],
            cwd=MANIFEST,
            env=env,
            check=True,
        )
        result = subprocess.run(
            [
                str(executable),
                "-c",
                "import importlib.metadata as m,json; "
                "import mlx.core as mx; "
                "assert mx.metal.is_available(); "
                "print(json.dumps({n:m.version(n) for n in ('mlx','mlx-lm')}))",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        versions = json.loads(result.stdout)
        if versions != {"mlx": "0.32.4", "mlx-lm": "0.32.2"}:
            raise ValueError("ASC_MLX_INSTALLED_VERSION_MISMATCH")
        installed = {
            "owner": "advance-screening",
            "schema_version": 1,
            "poetry_lock_sha256": lock,
            "source_lock_sha256": artifacts.digest(MANIFEST / "source-lock.json"),
            "python": str(executable),
            "versions": versions,
            "quality_admitted": False,
        }
        artifacts.save(root / "installation.json", installed)
    event("mlx_installed", versions=versions, quality_admitted=False)
    return installed


def installation(root: Path) -> dict[str, Any]:
    artifacts.owner_root(root)
    installed = json.loads((root / "installation.json").read_text())
    if (
        installed.get("owner") != "advance-screening"
        or installed.get("poetry_lock_sha256")
        != artifacts.digest(MANIFEST / "poetry.lock")
        or installed.get("source_lock_sha256")
        != artifacts.digest(MANIFEST / "source-lock.json")
    ):
        raise ValueError("ASC_MLX_INSTALLATION_MISMATCH")
    expected = root / "envs" / installed["poetry_lock_sha256"] / "bin/python"
    if installed["python"] != str(expected) or not expected.is_file():
        raise ValueError("ASC_MLX_EXECUTABLE_MISMATCH")
    return installed


def fetch(root: Path, *, stop: threading.Event | None = None) -> None:
    """Fetch exact original tensors; GGUF is never used as training weights."""
    require_metal()
    installed = installation(root)
    manifest = source_manifest()
    with artifacts.instance_lock(root, "training-source"):
        executable = Path(installed["python"])
        child = subprocess.Popen(
            [str(executable), str(MANIFEST / "asc_mlx_fetch.py"), "--root", str(root)],
            env=environment(root, executable),
        )
        started = time.monotonic()
        try:
            while child.poll() is None:
                if (
                    stop is not None and stop.is_set()
                ) or time.monotonic() - started > 6 * 3600:
                    raise ValueError("ASC_MLX_SOURCE_FETCH_INTERRUPTED")
                time.sleep(2)
            if child.returncode != 0:
                raise ValueError("ASC_MLX_SOURCE_FETCH_FAILED")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)
        for row in manifest["files"]:
            artifacts.verify_model(row, root / "source" / row["file"])
        artifacts.save(
            root / "source-inventory.json",
            {
                "owner": "advance-screening",
                "manifest_sha256": artifacts.digest(MANIFEST / "source-lock.json"),
                "files": manifest["files"],
            },
        )
    event("mlx_source_ready", files=len(manifest["files"]), quality_admitted=False)


def require_memory(root: Path, host: dict[str, Any]) -> None:
    if not hardware.memory_safe(host, 6_979_321_856):
        artifacts.save(
            root / "status.json",
            {
                "owner": "advance-screening",
                "state": "BLOCKED_MEMORY",
                "quality_admitted": False,
            },
        )
        raise ValueError("ASC_MLX_BLOCKED_MEMORY")


def computation(
    root: Path,
    action: str,
    request: Path | None,
    request_sha256: str | None,
    inference_root: Path | None,
    *,
    runtime_held: bool = False,
    stop: threading.Event | None = None,
) -> None:
    """Run only the owned executor under a bounded native memory monitor."""
    host = require_metal()
    if inference_root is None or inference_root.is_symlink():
        raise ValueError("ASC_MLX_OWN_INFERENCE_ROOT_REQUIRED")
    inference_root = artifacts.owner_root(inference_root)
    config = json.loads((inference_root / "config.json").read_text())
    if config.get("owner") != "advance-screening":
        raise ValueError("ASC_MLX_OWN_INFERENCE_ROOT_REQUIRED")
    installed = installation(root)
    manifest = source_manifest()
    inventory = json.loads((root / "source-inventory.json").read_text())
    if inventory.get("manifest_sha256") != artifacts.digest(
        MANIFEST / "source-lock.json"
    ):
        raise ValueError("ASC_MLX_SOURCE_INVENTORY_MISMATCH")
    # The source is immutable even after a previous successful fetch.
    require_memory(root, host)
    for row in manifest["files"]:
        artifacts.verify_model(row, root / "source" / row["file"])
    require_memory(root, host)
    quantized = quantized_base(root)
    executable = Path(installed["python"])
    command = [str(executable), str(MANIFEST / "asc_mlx_runner.py"), action]
    if action == "prepare":
        quantized.parent.mkdir(exist_ok=True)
        destination = quantized
        command += ["--source", str(root / "source")]
    else:
        if (
            request is None
            or request_sha256 is None
            or re.fullmatch(r"[0-9a-f]{64}", request_sha256) is None
            or request.is_symlink()
            or not request.is_file()
            or request.stat().st_size > 32 * 1024**2
            or artifacts.digest(request) != request_sha256
        ):
            raise ValueError("ASC_MLX_REQUEST_DIGEST_OR_SIZE_INVALID")
        destination = root / "jobs" / request_sha256
        destination.parent.mkdir(exist_ok=True)
        command += [
            "--source",
            str(quantized),
            "--request",
            str(request.resolve()),
            "--request-sha256",
            request_sha256,
        ]
    command += ["--destination", str(destination)]
    # Existing native supervision holds runtime.lock for its whole lifetime.
    # A running inference service fails closed here; it is never killed by MLX.
    with (
        (
            contextlib.nullcontext()
            if runtime_held
            else artifacts.instance_lock(inference_root, "runtime.lock")
        ),
        artifacts.instance_lock(root, "training-compute"),
    ):
        prepare_destination(root, destination, action)
        log = root / "computation.log"
        if log.is_symlink():
            raise ValueError("ASC_MLX_LOG_SYMLINK")
        with log.open("ab") as stream:
            artifacts.private(log)
            child = subprocess.Popen(
                command,
                env=environment(root, executable),
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
            started = time.monotonic()
            reason = "ASC_MLX_COMPUTE_FAILED"
            try:
                while child.poll() is None:
                    if stop is not None and stop.is_set():
                        raise ValueError("ASC_MLX_COMPUTE_INTERRUPTED")
                    if not hardware.memory_safe(host, 0):
                        reason = "ASC_MLX_CRITICAL_MEMORY_PRESSURE"
                        raise ValueError(reason)
                    if time.monotonic() - started > 6 * 3600:
                        reason = "ASC_MLX_COMPUTE_TIMEOUT"
                        raise ValueError(reason)
                    artifacts.save(
                        root / "status.json",
                        {
                            "owner": "advance-screening",
                            "state": "RUNNING",
                            "action": action,
                            "quality_admitted": False,
                        },
                    )
                    time.sleep(2)
                if child.returncode != 0:
                    raise ValueError(reason)
                artifacts.save(
                    root / "status.json",
                    {
                        "owner": "advance-screening",
                        "state": "SUCCEEDED",
                        "action": action,
                        "output": str(destination),
                        "quality_admitted": False,
                    },
                )
            except BaseException:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=10)
                artifacts.save(
                    root / "status.json",
                    {
                        "owner": "advance-screening",
                        "state": "FAILED",
                        "action": action,
                        "reason": reason,
                        "quality_admitted": False,
                    },
                )
                raise
    event("mlx_computation_succeeded", action=action, quality_admitted=False)


def export(root: Path, inference_root: Path, adapter: Path, result_sha256: str) -> None:
    """Export one owned candidate without loading or replacing inference weights."""
    import asc_host_install as installer

    installed = installation(root)
    inference_root = artifacts.owner_root(inference_root)
    config = json.loads((inference_root / "config.json").read_text())
    bundle = Path(config["bundle"])
    if (
        config.get("owner") != "advance-screening"
        or bundle.parent.resolve() != (inference_root / "bundles").resolve()
        or bundle.is_symlink()
        or installer.verify_bundle(bundle) != bundle.name
        or json.loads((bundle / "model-lock.json").read_text())
        != json.loads(BASE_LOCK.read_text())
        or json.loads((bundle / "source-lock.json").read_text())
        != json.loads((HERE / "source-lock.json").read_text())
    ):
        raise ValueError("ASC_MLX_EXPORT_ENGINE_PROVENANCE_INVALID")
    if (
        adapter.is_symlink()
        or adapter.parent.resolve() != (root / "jobs").resolve()
        or re.fullmatch(r"[0-9a-f]{64}", adapter.name) is None
        or re.fullmatch(r"[0-9a-f]{64}", result_sha256) is None
        or (adapter / "result.json").stat().st_size > 32 * 1024
        or artifacts.digest(adapter / "result.json") != result_sha256
    ):
        raise ValueError("ASC_MLX_EXPORT_OWN_CANDIDATE_REQUIRED")
    result = json.loads((adapter / "result.json").read_text())
    base = quantized_base(root)
    if result.get("request_sha256") != adapter.name or result.get(
        "base_inventory_sha256"
    ) != artifacts.digest(base / "asc-inventory.json"):
        raise ValueError("ASC_MLX_EXPORT_BASE_LINEAGE_INVALID")
    source = next(
        row for row in source_manifest()["files"] if row["file"] == "config.json"
    )
    configuration = root / "source/config.json"
    artifacts.verify_model(source, configuration)
    destination = root / "exports" / result_sha256
    with artifacts.instance_lock(root, "training-compute"):
        destination.parent.mkdir(exist_ok=True)
        prepare_destination(root, destination, "export")
        executable = Path(installed["python"])
        subprocess.run(
            [
                str(executable),
                str(MANIFEST / "asc_mlx_export.py"),
                "--adapter",
                str(adapter),
                "--result-sha256",
                result_sha256,
                "--config",
                str(configuration),
                "--config-sha256",
                source["sha256"],
                "--library",
                str(bundle / "engine/gguf-py"),
                "--destination",
                str(destination),
            ],
            env=environment(root, executable),
            timeout=120,
            check=True,
        )
    event("mlx_adapter_exported", result_sha256=result_sha256, quality_admitted=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("install", "fetch", "prepare", "train", "export")
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--request-sha256")
    parser.add_argument("--inference-root", type=Path)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--adapter-result-sha256")
    args = parser.parse_args()
    root = artifacts.owner_root(args.root)
    if args.action == "install":
        install(root)
    elif args.action == "fetch":
        fetch(root)
    elif args.action == "export":
        if (
            args.inference_root is None
            or args.adapter is None
            or args.adapter_result_sha256 is None
        ):
            parser.error(
                "export requires inference-root, adapter and adapter-result-sha256"
            )
        export(root, args.inference_root, args.adapter, args.adapter_result_sha256)
    else:
        computation(
            root, args.action, args.request, args.request_sha256, args.inference_root
        )


if __name__ == "__main__":
    main()
