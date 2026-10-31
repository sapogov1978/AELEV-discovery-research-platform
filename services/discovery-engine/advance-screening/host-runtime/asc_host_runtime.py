"""Supervise one pinned local model; never receive shell commands or queue access."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import http.server
import json
import os
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, TextIO

import asc_host_artifacts as artifacts
import asc_host_client_export as client_export
import asc_host_hardware as hardware
import asc_host_learning as learning
import asc_host_native_bridge as native_bridge

RUN_ID = str(uuid.uuid4())


@contextlib.contextmanager
def append_log(path: Path) -> Generator[TextIO]:
    """Preserve previous runs; refuse symlinks and persist before returning."""
    if path.is_symlink():
        raise ValueError("RUNTIME_LOG_SYMLINK_FORBIDDEN")
    descriptor = os.open(
        path,
        os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        artifacts.private(path)
        # A killed writer may leave an incomplete last line. Preserve its bytes
        # but separate the next record rather than joining two JSON objects.
        with path.open("rb") as previous:
            previous.seek(0, os.SEEK_END)
            if previous.tell():
                previous.seek(-1, os.SEEK_END)
                if previous.read(1) != b"\n":
                    stream.write("\n")
        try:
            yield stream
        finally:
            stream.flush()
            os.fsync(stream.fileno())
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)


def current_engine_log(path: Path, offset: int) -> str:
    with path.open("rb") as stream:
        stream.seek(offset)
        return stream.read().decode("utf-8", errors="replace")


def command(config: dict[str, Any]) -> list[str]:
    backend = config["selection"]["backend"]
    adapter: list[str] = []
    if config.get("adapter"):
        path = Path(config["adapter"])
        if path.is_symlink() or artifacts.digest(path) != config.get("adapter_digest"):
            raise ValueError("ASC_TRAINING_SELECTED_ADAPTER_INVALID")
        adapter = ["--lora", str(path)]
    return [
        config["binary"],
        "-m",
        config["model"],
        "--host",
        "127.0.0.1",
        "--port",
        str(config["port"]),
        "-c",
        "4096",
        "-np",
        "1",
        "-t",
        str(config["threads"]),
        "-tb",
        str(config["threads"]),
        "-b",
        "256" if backend == "cpu" else "512",
        "-ub",
        "256" if backend == "cpu" else "512",
        "-ngl",
        "0" if backend == "cpu" else "999",
        "--jinja",
        "--reasoning-budget",
        "0",
        "--cache-type-k",
        "q8_0",
        "--cache-type-v",
        "q8_0",
        "--flash-attn",
        "on",
        "--load-mode",
        "none",
        "--no-repack",
        "--no-context-shift",
        "--no-webui",
        "--api-key-file",
        config["api_key"],
        "-lv",
        # This pinned engine maps library INFO (including offload proof) to
        # verbosity 4; level 3 hides it and causes a false offload failure.
        "4",
    ] + adapter


def state(
    root: Path,
    config: dict[str, Any],
    value: str,
    reason: str | None = None,
    *,
    exit_code: int | None = None,
) -> None:
    path = root / "status.json"
    previous: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    updated_at = datetime.now(UTC).isoformat()
    last_error = previous.get("last_error")
    # A repeated heartbeat must not move the original failure time.
    if reason is not None and (
        not last_error
        or (previous.get("state"), previous.get("reason")) != (value, reason)
        or previous.get("run_id") != RUN_ID
    ):
        last_error = {
            "state": value,
            "reason": reason,
            "recorded_at": updated_at,
            "run_id": RUN_ID,
            "exit_code": exit_code,
        }
    snapshot: dict[str, Any] = {
        "owner": "advance-screening",
        "state": value,
        "reason": reason,
        "updated_at": updated_at,
        "run_id": RUN_ID,
        "supervisor_pid": os.getpid(),
        "backend": config["selection"]["backend"],
        "model_digest": config["model_digest"],
        "engine_digest": config["binary_digest"],
        "adapter_digest": config.get("adapter_digest"),
        "admission": "NOT_GRANTED",
        "last_error": last_error,
        "exit_code": exit_code,
    }
    if any(previous.get(key) != snapshot[key] for key in ("state", "reason", "run_id")):
        with append_log(root / "state-history.jsonl") as journal:
            journal.write(json.dumps(snapshot, sort_keys=True) + "\n")
    artifacts.save(path, snapshot)
    client_export.publish_status(config, snapshot)


def ready(config: dict[str, Any]) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", config["port"], timeout=2)
    try:
        connection.request(
            "GET",
            "/v1/models",
            headers={
                "Authorization": "Bearer " + Path(config["api_key"]).read_text().strip()
            },
        )
        response = connection.getresponse()
        return response.status == 200 and bool(
            json.loads(response.read(65536)).get("data")
        )
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def full_offload(log: str, backend: str) -> bool:
    if backend == "cpu":
        return True
    device = (
        ("MTL0" in log or "Metal device" in log)
        if backend == "metal"
        else "CUDA" in log
    )
    return device and any(
        int(loaded) == int(total) and int(total) > 0
        for loaded, total in re.findall(r"offloaded (\d+)/(\d+) layers to GPU", log)
    )


def bridge(config: dict[str, Any], root: Path) -> socketserver.BaseServer | None:
    if sys.platform == "win32":
        return None
    if config["host"]["system"] != "Linux":
        return None
    directory = Path(config["socket_directory"])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    artifacts.private(directory, directory=True)
    if config.get("client_directory"):
        client_export.client_mode(directory, config, directory=True)
    path = directory / "model.sock"
    if path.exists():
        if not path.is_socket():
            raise ValueError("REFUSING_FOREIGN_SOCKET_PATH")
        path.unlink()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def forward(self) -> None:
            allowed = {
                "GET": {"/health", "/v1/models"},
                "POST": {"/apply-template", "/tokenize", "/v1/chat/completions"},
            }
            if self.path not in allowed.get(self.command, set()) or self.headers.get(
                "Transfer-Encoding"
            ):
                self.send_error(400)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if size < 0 or size > 131072:
                self.send_error(413)
                return
            self.connection.settimeout(15)
            body = self.rfile.read(size)
            if len(body) != size:
                self.send_error(400)
                return
            upstream = http.client.HTTPConnection(
                "127.0.0.1", config["port"], timeout=900
            )
            try:
                upstream.request(
                    self.command,
                    self.path,
                    body,
                    {
                        "Content-Type": "application/json",
                        "Authorization": self.headers.get("Authorization", ""),
                    },
                )
                response = upstream.getresponse()
                data = response.read(1024 * 1024 + 1)
                if len(data) > 1024 * 1024:
                    raise ValueError("MODEL_RESPONSE_TOO_LARGE")
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (OSError, ValueError, http.client.HTTPException):
                self.send_error(503)
            finally:
                upstream.close()

        do_GET = forward
        do_POST = forward

    if sys.platform != "win32":

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        server = Server(str(path), Handler)
        path.chmod(0o600)
        if config.get("client_directory"):
            os.chown(path, -1, int(config["client_group"]))
            path.chmod(0o660)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
    return None


def rss_bytes(pid: int, system: str) -> int:
    if system == "Linux":
        text = Path(f"/proc/{pid}/status").read_text()
        match = re.search(r"VmRSS:\s+(\d+) kB", text)
        return int(match[1]) * 1024 if match else 0
    if system == "Darwin":
        return int(hardware.output(["/bin/ps", "-o", "rss=", "-p", str(pid)])) * 1024
    # Windows working-set accounting is provided by the process owner's CIM view.
    return int(
        hardware.output(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"(Get-Process -Id {pid}).WorkingSet64",
            ]
        )
    )


def retry_pause(root: Path, config: dict[str, Any], stop: threading.Event) -> None:
    """Keep blocked/failed state fresh while waiting, without busy retrying."""
    previous = json.loads((root / "status.json").read_text())
    for _ in range(15):
        if stop.wait(2):
            return
        state(root, config, previous["state"], previous["reason"])


def supervise(root: Path, *, runtime_lock_fd: int | None = None) -> None:
    config = json.loads((root / "config.json").read_text())
    if (
        config["owner"] != "advance-screening"
        or artifacts.digest(Path(config["binary"])) != config["binary_digest"]
    ):
        raise ValueError("ENGINE_IDENTITY_MISMATCH")
    model = config["model_identity"]
    model_confirmed = not config.get("native_compute")
    if model_confirmed:
        artifacts.verify_model(model, Path(config["model"]))
    stop = threading.Event()

    def stop_handler(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    server = bridge(config, root)
    backend = config["selection"]["backend"]
    native = (
        native_bridge.Client(root, config, RUN_ID)
        if config.get("native_compute")
        else None
    )
    native_thread: threading.Thread | None = None
    if native is not None:
        state(root, config, "STARTING")
        native_thread = threading.Thread(target=native.run, args=(stop,), daemon=True)
        native_thread.start()
    try:
        while not stop.is_set():
            if native is not None and not model_confirmed:
                last_pulse = 0.0

                def pulse(config: dict[str, Any] = config) -> None:
                    nonlocal last_pulse
                    if time.monotonic() - last_pulse >= 2:
                        state(
                            root, config, "STARTING", "ASC_NATIVE_MODEL_CACHE_RESTORING"
                        )
                        last_pulse = time.monotonic()

                try:
                    native.restore_model(pulse=pulse, stop=stop)
                    artifacts.verify_model(model, Path(config["model"]))
                    model_confirmed = True
                except (OSError, ValueError, KeyError, TypeError) as error:
                    code = str(error)
                    if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None:
                        code = "ASC_NATIVE_MODEL_CACHE_UNAVAILABLE"
                    state(root, config, "WAITING_NATIVE_BRIDGE", code)
                    retry_pause(root, config, stop)
                    continue
            if native is not None and not native.healthy():
                state(
                    root,
                    config,
                    "WAITING_NATIVE_BRIDGE",
                    native.failure_code,
                )
                stop.wait(2)
                continue
            task = learning.pending(root)
            if task is not None:
                updating = threading.Event()

                def learning_heartbeat(
                    updating: threading.Event = updating,
                    config: dict[str, Any] = config,
                ) -> None:
                    while not updating.wait(2):
                        state(root, config, "TRAINING")

                heartbeat = threading.Thread(target=learning_heartbeat, daemon=True)
                heartbeat.start()
                try:
                    state(root, config, "TRAINING")
                    learning.execute(root, task, stop, runtime_lock_fd=runtime_lock_fd)
                finally:
                    updating.set()
                    heartbeat.join(timeout=3)
                config = json.loads((root / "config.json").read_text())
                stop.wait(5)
                continue
            required = 2 * 1024**3 if backend == "cuda" else int(6.5 * 1024**3)
            if not hardware.memory_safe(config["host"], required):
                state(root, config, "BLOCKED_MEMORY", "HOST_MEMORY_BUDGET_UNAVAILABLE")
                retry_pause(root, config, stop)
                continue
            # WDDM does not expose per-process VRAM. Like container PID
            # namespaces, it needs conservative accounting of selected GPUs.
            device_accounting = bool(config["host"].get("container")) or (
                config["host"]["system"] == "Windows"
            )
            devices = config["selection"].get("devices", [])
            if backend == "cuda" and (
                not hardware.cuda_budget(devices, 6144)
                or (
                    device_accounting
                    and hardware.cuda_device_bytes(devices)
                    > max(0, config["memory_gib"] * 1024**3 - 6144 * 1024**2)
                )
            ):
                state(root, config, "BLOCKED_MEMORY", "GPU_MEMORY_BUDGET_UNAVAILABLE")
                retry_pause(root, config, stop)
                continue
            try:
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", config["port"]))
            except OSError:
                state(root, config, "FAILED", "MODEL_PORT_UNAVAILABLE")
                retry_pause(root, config, stop)
                continue
            environment = artifacts.child_environment()
            environment["CUDA_VISIBLE_DEVICES"] = (
                ",".join(config["selection"]["devices"]) if backend == "cuda" else ""
            )
            environment["GGML_CACHE_DIR"] = str(root / "shader-cache")
            state(root, config, "STARTING")
            with append_log(root / "engine.log") as log:
                log.write(
                    json.dumps(
                        {
                            "event": "engine_start",
                            "run_id": RUN_ID,
                            "recorded_at": datetime.now(UTC).isoformat(),
                        }
                    )
                    + "\n"
                )
                log.flush()
                offset = (root / "engine.log").stat().st_size
                try:
                    child = subprocess.Popen(
                        command(config), env=environment, stdout=log, stderr=log
                    )
                except OSError:
                    state(root, config, "FAILED", "MODEL_PROCESS_START_FAILED")
                    retry_pause(root, config, stop)
                    continue
                try:
                    started = time.monotonic()
                    confirmed = False
                    failure_reported = False
                    while child.poll() is None and not stop.wait(2):
                        if native is not None and not native.healthy():
                            state(
                                root,
                                config,
                                "WAITING_NATIVE_BRIDGE",
                                native.failure_code,
                            )
                            failure_reported = True
                            break
                        if learning.pending(root) is not None:
                            break
                        if (
                            backend == "cuda"
                            and (
                                hardware.cuda_device_bytes(devices)
                                if device_accounting
                                else hardware.cuda_process_bytes(child.pid)
                            )
                            > config["memory_gib"] * 1024**3
                        ):
                            state(
                                root,
                                config,
                                "BLOCKED_MEMORY",
                                (
                                    "GPU_DEVICE_BUDGET_EXCEEDED"
                                    if device_accounting
                                    else "GPU_PROCESS_BUDGET_EXCEEDED"
                                ),
                            )
                            failure_reported = True
                            break
                        if (
                            not hardware.memory_safe(config["host"], 512 * 1024**2)
                            or rss_bytes(child.pid, config["host"]["system"])
                            > config["memory_gib"] * 1024**3
                        ):
                            state(
                                root,
                                config,
                                "BLOCKED_MEMORY",
                                "HOST_MEMORY_PRESSURE_OR_PROCESS_BUDGET",
                            )
                            failure_reported = True
                            break
                        if not confirmed and ready(config):
                            if not full_offload(
                                current_engine_log(root / "engine.log", offset), backend
                            ):
                                state(
                                    root,
                                    config,
                                    "FAILED",
                                    "FULL_GPU_OFFLOAD_NOT_CONFIRMED",
                                )
                                failure_reported = True
                                break
                            confirmed = True
                        state(root, config, "READY" if confirmed else "STARTING")
                        if not confirmed and time.monotonic() - started > 900:
                            state(root, config, "FAILED", "MODEL_STARTUP_TIMEOUT")
                            failure_reported = True
                            break
                    if (
                        child.poll() is not None
                        and not stop.is_set()
                        and not failure_reported
                    ):
                        state(
                            root,
                            config,
                            "FAILED",
                            "MODEL_PROCESS_EXITED",
                            exit_code=child.returncode,
                        )
                finally:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=15)
                    log.write(
                        json.dumps(
                            {
                                "event": "engine_exit",
                                "run_id": RUN_ID,
                                "exit_code": child.returncode,
                                "recorded_at": datetime.now(UTC).isoformat(),
                            }
                        )
                        + "\n"
                    )
            if learning.pending(root) is None:
                retry_pause(root, config, stop)
    finally:
        stop.set()
        if native_thread is not None:
            native_thread.join(timeout=12)
        if server is not None:
            server.shutdown()
            server.server_close()
        state(root, config, "STOPPED")
        if (
            native is not None
            and native_thread is not None
            and not native_thread.is_alive()
        ):
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                native.publish()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    with artifacts.instance_lock(root, "runtime.lock") as runtime_lock_fd:
        supervise(root, runtime_lock_fd=runtime_lock_fd)
