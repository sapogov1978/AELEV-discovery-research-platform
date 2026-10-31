"""Local authenticated Metal cache bridge; never a host command interface."""

from __future__ import annotations

import http.server
import json
import logging
import re
import threading
import time
from typing import Any, cast

from .events import encode, object_value
from .native_compute_state import NativeComputeState
from .training_protocol import MAX_PLAN_BYTES, identifier


class NativeBridgeServer(http.server.ThreadingHTTPServer):
    """Only publish this Docker port on host loopback, never on the LAN."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address: tuple[str, int], state: NativeComputeState) -> None:
        self.native = state
        self.clients = threading.BoundedSemaphore(4)
        self.progress_at = time.monotonic()
        super().__init__(address, NativeBridgeHandler)

    def service_actions(self) -> None:
        self.progress_at = time.monotonic()

    def get_request(self) -> tuple[Any, Any]:
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.clients.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except (OSError, RuntimeError):
            self.clients.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.clients.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        logging.getLogger(__name__).warning("native_bridge_connection_failed")


class NativeBridgeHandler(http.server.BaseHTTPRequestHandler):
    @property
    def native(self) -> NativeComputeState:
        return cast(NativeBridgeServer, self.server).native

    def log_message(self, format: str, *args: Any) -> None:
        """No tokens, request bodies, plan records or private paths in logs."""

    def reply(self, status: int, raw: bytes, *, binary: bool = False) -> None:
        self.send_response(status)
        self.send_header(
            "Content-Type", "application/octet-stream" if binary else "application/json"
        )
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def dispatch(self) -> None:
        supplied = self.headers.get_all("Authorization", [])
        if len(supplied) != 1 or not self.native.authorized(supplied[0]):
            self.reply(403, b'{"code":"ASC_NATIVE_IDENTITY_REJECTED"}')
            return
        if (
            self.headers.get_all("Transfer-Encoding", [])
            or len(self.headers.get_all("Content-Length", [])) > 1
        ):
            self.reply(400, b'{"code":"ASC_NATIVE_FRAMING_INVALID"}')
            return
        simple = {
            ("POST", "/v1/native/binding"),
            ("POST", "/v1/native/status"),
            ("GET", "/v1/native/pending"),
            ("POST", "/v1/native/checkpoint"),
            ("GET", "/v1/native/model"),
        }
        artifact = re.fullmatch(r"/v1/native/artifacts/([a-f0-9]{64})", self.path)
        model_chunk = re.fullmatch(r"/v1/native/model/chunks/([0-9]{1,12})", self.path)
        if (
            (self.command, self.path) not in simple
            and not (artifact and self.command in {"GET", "PUT"})
            and not (model_chunk and self.command == "GET")
        ):
            self.reply(404, b'{"code":"ASC_NATIVE_ROUTE_REJECTED"}')
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = (
                MAX_PLAN_BYTES
                if artifact or self.path.endswith("checkpoint")
                else 65536
            )
            if not 0 <= size <= limit or self.command == "GET" and size:
                self.reply(413, b'{"code":"ASC_NATIVE_REQUEST_TOO_LARGE"}')
                return
            raw = self.rfile.read(size) if size else b""
            if len(raw) != size:
                raise ValueError("ASC_NATIVE_SHORT_REQUEST")
            if self.path == "/v1/native/binding":
                answer: Any = self.native.bind(object_value(json.loads(raw)))
            elif self.path == "/v1/native/model":
                answer = self.native.model_info()
            elif model_chunk is not None:
                self.reply(
                    200, self.native.model_chunk(int(model_chunk[1])), binary=True
                )
                return
            else:
                runs = self.headers.get_all("X-Aelev-Native-Run", [])
                if len(runs) != 1:
                    raise ValueError("ASC_NATIVE_PUBLISHER_REQUIRED")
                run = identifier(runs[0])
                if self.path == "/v1/native/status":
                    answer = self.native.publish_status(
                        object_value(json.loads(raw)), run
                    )
                elif self.path == "/v1/native/pending":
                    answer = {
                        "owner": "advance-screening",
                        "pending": self.native.pending(run),
                    }
                elif self.path == "/v1/native/checkpoint":
                    answer = self.native.checkpoint(run, object_value(json.loads(raw)))
                elif artifact is not None and self.command == "PUT":
                    answer = self.native.put_artifact(run, artifact[1], raw)
                elif artifact is not None:
                    self.reply(200, self.native.artifact(run, artifact[1]), binary=True)
                    return
                else:
                    raise ValueError("ASC_NATIVE_ROUTE_REJECTED")
            self.reply(200, encode(answer))
        except (OSError, ValueError, KeyError, TypeError) as error:
            code = str(error)
            if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None:
                code = "ASC_NATIVE_REQUEST_REJECTED"
            self.reply(409, encode({"code": code}))

    do_GET = dispatch
    do_POST = dispatch
    do_PUT = dispatch
