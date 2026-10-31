"""Small software supervisor fixture for an isolated real launchd transfer."""

import argparse
import http.server
import json
import os
import secrets
import signal
import subprocess
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

import asc_host_artifacts as artifacts

parser = argparse.ArgumentParser()
parser.add_argument("--root", type=Path, required=True)
root = parser.parse_args().root
config = json.loads((root / "config.json").read_bytes())
run = str(uuid.uuid4())
stopped = threading.Event()


def stop_handler(_signal: int, _frame: FrameType | None) -> None:
    stopped.set()


signal.signal(signal.SIGTERM, stop_handler)
signal.signal(signal.SIGINT, stop_handler)


def state(name: str) -> None:
    artifacts.save(
        root / "status.json",
        {
            "owner": "advance-screening",
            "state": name,
            "updated_at": datetime.now(UTC).isoformat(),
            "run_id": run,
            "supervisor_pid": os.getpid(),
            "backend": "metal",
            "model_digest": config["model_digest"],
            "engine_digest": config["binary_digest"],
            "adapter_digest": None,
            "admission": "NOT_GRANTED",
        },
    )


class HTTP(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        expected = "Bearer " + Path(config["api_key"]).read_text().strip()
        ok = self.path == "/v1/models" and secrets.compare_digest(
            self.headers.get("Authorization", ""), expected
        )
        raw = b'{"data":[{"id":"software-fixture-not-Qwen"}]}' if ok else b"{}"
        self.send_response(200 if ok else 403)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


with artifacts.instance_lock(root, "runtime.lock"):
    child = subprocess.Popen(config["fixture_command"])
    server = http.server.ThreadingHTTPServer(("127.0.0.1", config["port"]), HTTP)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with (root / "fixture-starts.jsonl").open("a") as output:
        output.write(
            json.dumps({"pid": os.getpid(), "child_pid": child.pid, "run": run}) + "\n"
        )
        output.flush()
        os.fsync(output.fileno())
    try:
        while not stopped.is_set():
            # A started replacement is intentionally NOT marked model-ready.
            state("STARTING" if config.get("native_compute") else "READY")
            stopped.wait(0.2)
    finally:
        child.terminate()
        child.wait(timeout=3)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        state("STOPPED")
