"""Bounded mTLS facade for the same owner's private model process."""

from __future__ import annotations

import argparse
import http.client
import http.server
import json
import logging
import re
import ssl
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .compute_learning import TrainingInbox
from .events import encode, object_value
from .native_compute_state import NativeComputeState
from .training_protocol import MAX_PLAN_BYTES, OWNER, TrainingProfile, identifier
from .workload_identity import ServerIdentity, identity

ALLOWED = {
    "GET": {"/v1/models", "/v1/runtime/status", "/v1/runtime/bootstrap"},
    "POST": {"/apply-template", "/tokenize", "/v1/chat/completions"},
}
REQUEST_BYTES = 131072
RESPONSE_BYTES = 1048576


def peer_allowed(
    certificate: dict[str, Any], installation_id: str, trust_domain: str = "drp.local"
) -> bool:
    """A valid unrelated certificate from the same CA is still unauthorized."""
    identities = [
        value for kind, value in certificate.get("subjectAltName", ()) if kind == "URI"
    ]
    return identities == [identity(trust_domain, "control", installation_id)]


def runtime_state(root: Path, installation_id: str) -> dict[str, Any]:
    """Preserve the engine's timestamp; serving HTTP does not refresh readiness."""
    path = root / "status.json"
    if path.is_symlink() or path.stat().st_size > 65536:
        raise ValueError("ASC_COMPUTE_STATUS_INVALID")
    state = object_value(json.loads(path.read_bytes()))
    if state.get("owner") != "advance-screening":
        raise ValueError("ASC_COMPUTE_STATUS_OWNER_INVALID")
    return {**state, "installation_id": installation_id}


class ComputeServer(http.server.ThreadingHTTPServer):
    """The backend is fixed loopback, never a URL from an incoming request."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        *,
        root: Path,
        installation_id: str,
        backend_port: int,
        credentials: Path,
        training_profile: TrainingProfile | None = None,
        spire_environment: str | None = None,
        trust_domain: str = "drp.local",
        native: NativeComputeState | None = None,
    ) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", installation_id):
            raise ValueError("ASC_COMPUTE_INSTALLATION_INVALID")
        if not 1 <= backend_port <= 65535:
            raise ValueError("ASC_COMPUTE_BACKEND_PORT_INVALID")
        self.root = root
        self.native = native
        if native is not None and (
            native.root != root
            or native.expected["installation_id"] != installation_id
            or native.expected["backend_port"] != backend_port
            or native.profile != training_profile
        ):
            raise ValueError("ASC_COMPUTE_NATIVE_SCOPE_MISMATCH")
        self.training_profile = training_profile
        self.installation_id = installation_id
        self.backend_port = backend_port
        self.trust_domain = trust_domain
        self.identity = (
            ServerIdentity(
                credentials,
                identity(trust_domain, "compute", installation_id),
                spire_environment,
            )
            if spire_environment is not None
            else None
        )
        self.slot = threading.BoundedSemaphore(1)
        self.progress_at = time.monotonic()
        self.clients = threading.BoundedSemaphore(8)
        paths = [
            credentials / name for name in ("server.crt", "server.key", "client-ca.crt")
        ]
        if self.identity is None and any(
            path.is_symlink() or not path.is_file() for path in paths
        ):
            raise ValueError("ASC_COMPUTE_CREDENTIALS_INVALID")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.verify_mode = ssl.CERT_REQUIRED
        if self.identity is None:
            context.load_cert_chain(str(paths[0]), str(paths[1]))
            context.load_verify_locations(cafile=str(paths[2]))
        # SPIRE may still be starting after a host reboot. Keep the listener
        # alive but fail every new handshake until a fresh identity is present;
        # do not consume the finite process-restart budget while waiting.
        super().__init__(address, ComputeHandler)
        self.context = context

    def service_actions(self) -> None:
        self.progress_at = time.monotonic()

    def get_request(self) -> tuple[ssl.SSLSocket, Any]:
        raw, address = super().get_request()
        raw.settimeout(10)
        try:
            context = self.context if self.identity is None else self.identity.current()
            secure = context.wrap_socket(
                raw, server_side=True, do_handshake_on_connect=False
            )
            return secure, address
        except (OSError, ValueError):
            raw.close()
            raise OSError("COMPUTE_TLS_IDENTITY_UNAVAILABLE") from None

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
        logging.getLogger(__name__).warning("compute_connection_failed")


class ComputeHandler(http.server.BaseHTTPRequestHandler):
    @property
    def compute(self) -> ComputeServer:
        return cast(ComputeServer, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        """Never log headers, model prompts, bodies, or credentials."""

    def reply(self, status: int, value: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(value)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(value)
        self.close_connection = True

    def forward(self) -> None:
        certificate = cast(ssl.SSLSocket, self.connection).getpeercert() or {}
        if (
            not peer_allowed(
                certificate, self.compute.installation_id, self.compute.trust_domain
            )
            or self.headers.get("X-Aelev-Installation") != self.compute.installation_id
        ):
            self.reply(403, b'{"code":"COMPUTE_IDENTITY_REJECTED"}')
            return
        training = self.training_route()
        if (
            (self.path not in ALLOWED.get(self.command, set()) and training is None)
            or self.headers.get("Transfer-Encoding") is not None
            or len(self.headers.get_all("Content-Length", [])) > 1
        ):
            self.reply(400, b'{"code":"COMPUTE_REQUEST_REJECTED"}')
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = -1
        limit = (
            MAX_PLAN_BYTES
            if training is not None and training[0] == "plans"
            else REQUEST_BYTES
        )
        if not 0 <= size <= limit or (self.command == "GET" and size):
            self.reply(413, b'{"code":"COMPUTE_REQUEST_SIZE"}')
            return
        if training is not None:
            self.training(training, size)
            return
        if self.path == "/v1/runtime/bootstrap":
            native = self.compute.native
            if native is None or native.weights is None:
                self.reply(503, b'{"code":"COMPUTE_BOOTSTRAP_UNAVAILABLE"}')
                return
            try:
                # NativeWeights was fully hashed when the facade started; info
                # rechecks its stable file identity without refreshing readiness.
                value = {
                    **native.expected,
                    "weights": native.weights.info()["model"],
                    "observed_at": datetime.now(UTC).isoformat(),
                    "runtime_ready": False,
                    "inference_requested": False,
                }
            except (OSError, ValueError, TypeError, KeyError):
                self.reply(503, b'{"code":"COMPUTE_BOOTSTRAP_UNAVAILABLE"}')
                return
            self.reply(200, encode(value))
            return
        if self.path == "/v1/runtime/status":
            try:
                state = (
                    {
                        **self.compute.native.status(),
                        "installation_id": self.compute.installation_id,
                    }
                    if self.compute.native is not None
                    else runtime_state(self.compute.root, self.compute.installation_id)
                )
            except (OSError, ValueError, TypeError):
                self.reply(503, b'{"code":"COMPUTE_STATUS_UNAVAILABLE"}')
                return
            self.reply(200, encode(state))
            return
        if not self.compute.slot.acquire(blocking=False):
            self.reply(429, b'{"code":"COMPUTE_BUSY"}')
            return
        connection: http.client.HTTPConnection | None = None
        try:
            body = self.rfile.read(size) if size else None
            if body is not None and len(body) != size:
                raise ValueError("COMPUTE_SHORT_REQUEST")
            if self.compute.native is None:
                host, port = "127.0.0.1", self.compute.backend_port
                key = (self.compute.root / "api.key").read_text().strip()
            else:
                host, port, key = self.compute.native.backend()
            connection = http.client.HTTPConnection(host, port, timeout=900)
            connection.request(
                self.command,
                self.path,
                body,
                {"Content-Type": "application/json", "Authorization": "Bearer " + key},
            )
            response = connection.getresponse()
            raw = response.read(RESPONSE_BYTES + 1)
            if len(raw) > RESPONSE_BYTES:
                raise ValueError("COMPUTE_RESPONSE_TOO_LARGE")
            if response.status != 200:
                status = response.status if response.status in {429, 503, 504} else 502
                self.reply(status, b'{"code":"COMPUTE_BACKEND_NOT_READY"}')
                return
            object_value(json.loads(raw))
            self.reply(200, raw)
        except (OSError, ValueError, http.client.HTTPException):
            self.reply(502, b'{"code":"COMPUTE_BACKEND_UNAVAILABLE"}')
        finally:
            if connection is not None:
                connection.close()
            self.compute.slot.release()

    def training_route(self) -> tuple[str, str] | None:
        if self.path == "/v1/training/capabilities" and self.command == "GET":
            return "capabilities", ""
        match = re.fullmatch(
            r"/v1/training/(plans|results|decisions)/([0-9a-f-]{36})", self.path
        )
        if match is None or self.command != (
            "GET" if match[1] == "results" else "POST"
        ):
            return None
        try:
            return match[1], identifier(match[2])
        except ValueError:
            return None

    def training(self, route: tuple[str, str], size: int) -> None:
        profile = self.compute.training_profile
        if profile is None:
            self.reply(503, b'{"code":"ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED"}')
            return
        if route[0] == "capabilities":
            self.reply(
                200,
                encode(
                    {
                        "owner": OWNER,
                        "installation_id": self.compute.installation_id,
                        "profile": profile,
                    }
                ),
            )
            return
        if not self.compute.slot.acquire(blocking=False):
            self.reply(429, b'{"code":"ASC_TRAINING_INBOX_BUSY"}')
            return
        try:
            inbox = TrainingInbox(self.compute.root, profile)
            if route[0] == "results":
                value = inbox.result(route[1])
                if value is None:
                    self.reply(404, b'{"code":"ASC_TRAINING_RESULT_PENDING"}')
                    return
            else:
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("ASC_TRAINING_SHORT_REQUEST")
                body = object_value(json.loads(raw))
                value = (
                    inbox.submit(route[1], body)
                    if route[0] == "plans"
                    else inbox.decide(route[1], body)
                )
            self.reply(200, encode(value))
        except (OSError, ValueError, KeyError, TypeError) as error:
            reason = str(error)
            if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", reason) is None:
                reason = "ASC_TRAINING_REMOTE_REQUEST_REJECTED"
            status = 429 if reason == "ASC_TRAINING_INBOX_BUSY" else 409
            self.reply(status, encode({"code": reason}))
        finally:
            self.compute.slot.release()

    do_GET = forward
    do_POST = forward


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--backend-port", type=int, required=True)
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18190)
    args = parser.parse_args()
    with ComputeServer(
        (args.listen, args.port),
        root=args.root,
        installation_id=args.installation_id,
        backend_port=args.backend_port,
        credentials=args.credentials,
    ) as server:
        server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()
