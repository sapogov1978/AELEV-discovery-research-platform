"""Container compute process: persistent owned state and no host control channel."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import logging
import os
import platform
import re
import signal
import sys
import threading
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from .compute_runtime import ComputeServer
from .compute_selection import validate as validate_selection
from .events import encode, object_value
from .installation_pki import atomic
from .native_compute_state import NativeComputeState
from .native_weights import WRITEBACK_BYTES

SERVICE = Path(__file__).resolve().parents[2]


def download_model(model: dict[str, Any], directory: Path) -> Path:
    """Resume verified ranges; retain a rejected owned partial, never overwrite it."""
    name = model["file"]
    if not isinstance(name, str) or Path(name).name != name or name in {"", ".", ".."}:
        raise ValueError("ASC_COMPUTE_MODEL_NAME_INVALID")
    if directory.is_symlink():
        raise ValueError("ASC_COMPUTE_DOWNLOAD_SYMLINK")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = directory / name

    def valid(path: Path) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as stream:
            return (
                path.stat().st_size == model["bytes"]
                and hashlib.file_digest(stream, "sha256").hexdigest() == model["sha256"]
            )

    if destination.exists() or destination.is_symlink():
        if valid(destination):
            return destination
        raise ValueError("ASC_COMPUTE_EXISTING_MODEL_DIFFERS")
    partial = directory / (name + ".installation-partial")
    marker = directory / (name + ".download.json")
    source = {
        key: model[key] for key in ("repository", "revision", "file", "bytes", "sha256")
    }
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_bytes()) != source:
            raise ValueError("ASC_COMPUTE_DOWNLOAD_OWNER_INVALID")
    else:
        if partial.exists() or partial.is_symlink():
            raise ValueError("ASC_COMPUTE_UNKNOWN_PARTIAL_PRESERVED")
        atomic(marker, encode(source))
    url = (
        f"https://huggingface.co/{model['repository']}/resolve/"
        f"{model['revision']}/{name}"
    )

    def preserve() -> None:
        if partial.exists():
            interrupted = directory / "interrupted"
            interrupted.mkdir(mode=0o700, exist_ok=True)
            partial.replace(interrupted / (str(uuid.uuid4()) + ".partial"))

    for attempt in range(3):
        if partial.is_symlink():
            raise ValueError("ASC_COMPUTE_DOWNLOAD_SYMLINK")
        offset = partial.stat().st_size if partial.exists() else 0
        if offset == model["bytes"] and valid(partial):
            partial.replace(destination)
            return destination
        if offset >= model["bytes"]:
            preserve()
            offset = 0
        try:
            request = urllib.request.Request(
                url, headers={"Range": f"bytes={offset}-"} if offset else {}
            )
            with urllib.request.urlopen(request, timeout=90) as response:
                if offset and response.status == 200:
                    preserve()
                    offset = 0
                elif offset and (
                    response.status != 206
                    or response.headers.get("Content-Range")
                    != f"bytes {offset}-{model['bytes'] - 1}/{model['bytes']}"
                ):
                    raise ValueError("ASC_COMPUTE_DOWNLOAD_RANGE_INVALID")
                if not offset and response.status != 200:
                    raise ValueError("ASC_COMPUTE_DOWNLOAD_STATUS_INVALID")
                with partial.open("ab" if partial.exists() else "xb") as output:
                    size = offset
                    synced = offset
                    while block := response.read(1024 * 1024):
                        size += len(block)
                        if size > model["bytes"]:
                            raise ValueError("ASC_COMPUTE_DOWNLOAD_SIZE_INVALID")
                        output.write(block)
                        if size - synced >= WRITEBACK_BYTES:
                            output.flush()
                            os.fsync(output.fileno())
                            synced = size
                    output.flush()
                    os.fsync(output.fileno())
            if not valid(partial):
                preserve()
                raise ValueError("ASC_COMPUTE_DOWNLOAD_DIGEST_INVALID")
        except (OSError, ValueError):
            if attempt == 2:
                raise ValueError("ASC_COMPUTE_DOWNLOAD_FAILED") from None
            time.sleep(2 * (attempt + 1))
            continue
        partial.replace(destination)
        return destination
    raise AssertionError("Unreachable bounded download loop")


def configure(
    root: Path, selection: dict[str, Any] | None = None
) -> tuple[Path, dict[str, Any]]:
    """Validate actual image bytes before creating the model runtime config."""
    native = SERVICE / "host-runtime"
    sys.path.insert(0, str(native))
    artifacts = importlib.import_module("asc_host_artifacts")
    hardware = importlib.import_module("asc_host_hardware")
    root = artifacts.owner_root(root)
    with artifacts.instance_lock(root, "configure.lock"):
        return configure_owned(root, native, artifacts, hardware, selection)


def configure_owned(
    root: Path,
    native: Path,
    artifacts: Any,
    hardware: Any,
    selection: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Caller holds the installation lock for this exact owned compute volume."""
    installed = object_value(json.loads((root / "installation.json").read_bytes()))
    if installed.get("owner") != "advance-screening":
        raise ValueError("ASC_COMPUTE_INSTALLATION_OWNER_INVALID")
    build = object_value(json.loads((SERVICE / "compute-build.json").read_bytes()))
    lock = object_value(json.loads((SERVICE / "model-lock.json").read_bytes()))
    binary = Path("/usr/local/bin/llama-server")
    if (
        build.get("owner") != "advance-screening"
        or build.get("engine_revision") != lock["llama_cpp_revision"]
        or build.get("engine_digest") != artifacts.digest(binary)
        or build.get("backend") not in {"cpu", "cuda"}
    ):
        raise ValueError("ASC_COMPUTE_IMAGE_IDENTITY_INVALID")
    backend = build["backend"]
    selection_path = root / "compute-selection.json"
    selected = None
    if selection is not None:
        selected = validate_selection(selection)
    if selection_path.exists() or selection_path.is_symlink():
        if selection_path.is_symlink():
            raise ValueError("ASC_COMPUTE_EXISTING_SELECTION_PRESERVED")
        previous_selection = validate_selection(json.loads(selection_path.read_bytes()))
        if selected is not None and previous_selection != selected:
            raise ValueError("ASC_COMPUTE_EXISTING_SELECTION_PRESERVED")
        selected = previous_selection
    if selected is not None:
        if selected["backend"] != backend:
            raise ValueError("ASC_COMPUTE_IMAGE_BACKEND_MISMATCH")
        if (
            selected["training"]
            and not importlib.import_module("asc_host_cuda_learning").available()
        ):
            raise ValueError("ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED")
        if not selection_path.exists():
            atomic(selection_path, encode(selected))
    devices: list[str] = []
    if backend == "cuda":
        rows = hardware.output(
            [
                "nvidia-smi",
                "--query-gpu=uuid,memory.total",
                "--format=csv,noheader,nounits",
            ]
        ).splitlines()
        visible = {row.split(",")[0].strip() for row in rows}
        if selected is not None and visible != set(selected["devices"]):
            raise ValueError("ASC_COMPUTE_CUDA_ISOLATION_UNVERIFIED")
        available_devices = [
            row.split(",")[0].strip()
            for row in rows
            if int(row.split(",")[1].strip()) >= 8192
        ]
        devices = selected["devices"] if selected is not None else available_devices[:1]
        if selected is not None and (set(devices) - set(available_devices)):
            raise ValueError("ASC_COMPUTE_SELECTED_CUDA_DEVICE_UNAVAILABLE")
        if not devices:
            raise ValueError("ASC_COMPUTE_CUDA_DEVICE_REQUIRED")
    runtime = artifacts.owner_root(root / "runtime")
    model = download_model(lock["models"][0], root / "weights")
    configuration = {
        "owner": "advance-screening",
        "host": {"system": "Linux", "container": True},
        "selection": {"backend": backend, "devices": devices},
        "binary": str(binary),
        "binary_digest": build["engine_digest"],
        "model": str(model),
        "model_identity": lock["models"][0],
        "model_digest": lock["models"][0]["sha256"],
        "api_key": str(artifacts.api_key(runtime)),
        "port": 18189,
        "threads": 2,
        "memory_gib": 8,
        "client_group": os.getgid(),
        "socket_directory": str(runtime / "socket"),
        "bundle": str(native),
    }
    if selected is not None:
        configuration["training_enabled"] = selected["training"]
    path = runtime / "config.json"
    if path.exists():
        previous = object_value(json.loads(path.read_bytes()))
        if any(
            previous.get(key) != configuration[key]
            for key in (
                "owner",
                "model_digest",
                "binary_digest",
                "selection",
                *(["training_enabled"] if selected is not None else []),
            )
        ):
            raise ValueError("ASC_COMPUTE_EXISTING_RELEASE_PRESERVED")
        configuration = previous
        if "client_group" not in configuration:
            configuration["client_group"] = os.getgid()
            atomic(path, encode(configuration))
    else:
        atomic(path, encode(configuration))
    learning = runtime / "learning"
    for name in ("requests", "results"):
        directory = artifacts.owner_root(learning / name)
        if not (directory / "owner.json").is_file():
            raise ValueError("ASC_COMPUTE_LEARNING_OWNER_INVALID")
    importlib.import_module("asc_host_learning").prepare(configuration, runtime)
    return runtime, installed


def serve(root: Path) -> None:
    runtime, installed = configure(root)
    artifacts = importlib.import_module("asc_host_artifacts")
    supervisor = importlib.import_module("asc_host_runtime")
    cuda_learning = importlib.import_module("asc_host_cuda_learning")
    from .training_protocol import CUDA_PROFILE

    configuration = object_value(json.loads((runtime / "config.json").read_bytes()))
    profile = (
        CUDA_PROFILE
        if configuration["selection"]["backend"] == "cuda"
        and configuration.get("training_enabled", True)
        and cuda_learning.available()
        else None
    )
    with (
        artifacts.instance_lock(runtime, "runtime.lock") as runtime_lock_fd,
        ComputeServer(
            ("0.0.0.0", 18190),
            root=runtime,
            installation_id=installed["installation_id"],
            backend_port=18189,
            credentials=(
                Path("/run/svid")
                if installed.get("identity_source") == "spire-file-v1"
                else root / "tls"
            ),
            training_profile=profile,
            spire_environment=(
                installed["environment"]
                if installed.get("identity_source") == "spire-file-v1"
                else None
            ),
            trust_domain=installed.get("trust_domain", "drp.local"),
        ) as server,
    ):
        atomic(
            runtime / "launch.json",
            encode({"owner": "advance-screening", "run_id": supervisor.RUN_ID}),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            supervisor.supervise(runtime, runtime_lock_fd=runtime_lock_fd)
        finally:
            server.shutdown()
            thread.join(timeout=10)


def configure_native(root: Path) -> tuple[Path, dict[str, Any], NativeComputeState]:
    """Prepare Docker-owned Metal state; never load a model inside Linux."""
    sys.path.insert(0, str(SERVICE / "host-runtime"))
    artifacts = importlib.import_module("asc_host_artifacts")
    root = artifacts.owner_root(root)
    with artifacts.instance_lock(root, "configure.lock"):
        installed = object_value(json.loads((root / "installation.json").read_bytes()))
        plan = object_value(json.loads((root / "native-plan.json").read_bytes()))
        lock = object_value(json.loads((SERVICE / "model-lock.json").read_bytes()))
        validate_native_plan(plan, installed, lock)
        runtime = artifacts.owner_root(root / "runtime")
        for name in ("requests", "results"):
            artifacts.owner_root(runtime / "learning" / name)
        state = NativeComputeState(
            runtime,
            installation_id=plan["installation_id"],
            node_id=plan["node_id"],
            model_digest=plan["model_digest"],
            engine_digest=plan["engine_digest"],
            backend_port=plan["backend_port"],
            training_profile=plan["training_profile"],
        )
        return runtime, installed, state


def validate_native_plan(
    plan: dict[str, Any], installed: dict[str, Any], lock: dict[str, Any]
) -> None:
    from .training_protocol import PROFILE, identifier

    expected = {
        "owner",
        "schema_version",
        "installation_id",
        "node_id",
        "model_digest",
        "engine_digest",
        "backend_port",
        "backend",
        "host_system",
        "training_profile",
    }
    if (
        set(plan) != expected
        or plan.get("owner") != "advance-screening"
        or type(plan.get("schema_version")) is not int
        or plan["schema_version"] != 1
        or installed.get("owner") != "advance-screening"
        or installed.get("installation_id") != plan.get("installation_id")
        or plan.get("model_digest") != lock["models"][0]["sha256"]
        or not isinstance(plan.get("engine_digest"), str)
        or re.fullmatch(r"[a-f0-9]{64}", plan["engine_digest"]) is None
        or type(plan.get("backend_port")) is not int
        or not 1024 <= plan["backend_port"] <= 65535
        or plan.get("host_system") != "Darwin"
        or plan.get("backend") != "metal"
        or plan.get("training_profile") not in (None, PROFILE)
    ):
        raise ValueError("ASC_NATIVE_INSTALLATION_PLAN_INVALID")
    identifier(plan["node_id"])


def prepare_native(
    root: Path, source: Path | None = None
) -> tuple[Path, dict[str, Any], NativeComputeState]:
    """Persist the canonical base file before admitting a native cache reader."""
    from .native_weights import import_model, record

    runtime, installed, native = configure_native(root)
    artifacts = importlib.import_module("asc_host_artifacts")
    root = artifacts.owner_root(root)
    model = object_value(json.loads((SERVICE / "model-lock.json").read_bytes()))[
        "models"
    ][0]
    with artifacts.instance_lock(root, "weights.lock"):
        directory = root / "weights"
        if source is None:
            download_model(model, directory)
        else:
            import_model(model, directory, source)
        native.weights = record(directory, native.directory / "base-model.json", model)
    return runtime, installed, native


def serve_native(root: Path) -> None:
    """The process heartbeat follows both listeners, not host model readiness."""
    from .native_compute_bridge import NativeBridgeServer
    from .training_protocol import write

    if platform.system() != "Linux" or not Path("/.dockerenv").is_file():
        raise ValueError("ASC_NATIVE_DOCKER_FACADE_REQUIRED")
    runtime, installed, native = prepare_native(root)
    stop = threading.Event()
    run = str(uuid.uuid4())

    def stopping(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    artifacts = importlib.import_module("asc_host_artifacts")
    with (
        artifacts.instance_lock(runtime, "runtime.lock"),
        ComputeServer(
            ("0.0.0.0", 18190),
            root=runtime,
            installation_id=installed["installation_id"],
            backend_port=native.expected["backend_port"],
            credentials=(
                Path("/run/svid")
                if installed.get("identity_source") == "spire-file-v1"
                else root / "tls"
            ),
            training_profile=native.profile,
            native=native,
            spire_environment=(
                installed["environment"]
                if installed.get("identity_source") == "spire-file-v1"
                else None
            ),
            trust_domain=installed.get("trust_domain", "drp.local"),
        ) as facade,
        NativeBridgeServer(("0.0.0.0", 18192), native) as bridge,
    ):
        write(runtime / "launch.json", {"owner": "advance-screening", "run_id": run})
        servers = (facade, bridge)
        threads = [
            threading.Thread(target=s.serve_forever, daemon=True) for s in servers
        ]
        for thread in threads:
            thread.start()
        try:
            while not stop.is_set():
                if not all(t.is_alive() for t in threads) or any(
                    time.monotonic() - s.progress_at > 10 for s in servers
                ):
                    raise ValueError("ASC_NATIVE_LISTENER_STALLED")
                write(
                    runtime / "status.json",
                    {
                        "owner": "advance-screening",
                        "run_id": run,
                        "state": "STARTING",
                        "reason": "NATIVE_FACADE_ALIVE",
                        "updated_at": datetime.now(UTC).isoformat(),
                    },
                )
                stop.wait(2)
        finally:
            for server in servers:
                server.shutdown()
            for thread in threads:
                thread.join(timeout=10)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("prepare", "serve", "prepare-native", "serve-native")
    )
    parser.add_argument("--root", type=Path, default=Path("/var/lib/aelev-compute"))
    parser.add_argument("--weights-source", type=Path)
    parser.add_argument("--selection-stdin", action="store_true")
    args = parser.parse_args()
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        selection = None
        if args.selection_stdin:
            if args.action != "prepare":
                raise ValueError("ASC_INSTALL_COMPUTE_SELECTION_INVALID")
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError("ASC_INSTALL_COMPUTE_SELECTION_INVALID")
            selection = validate_selection(json.loads(raw))
        if args.action == "prepare-native":
            prepare_native(args.root, args.weights_source)
        elif args.action == "serve-native":
            serve_native(args.root)
        elif args.action == "prepare":
            configure(args.root, selection)
        else:
            serve(args.root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        code = str(error)
        if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None:
            code = "ASC_COMPUTE_START_FAILED"
        logging.getLogger(__name__).error("compute_start_failed:%s", code)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
