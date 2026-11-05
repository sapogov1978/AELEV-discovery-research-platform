"""Installation-only HTTPS enrollment: one approved compute installation."""

from __future__ import annotations

import argparse
import http.server
import json
import logging
import ssl
import threading
from pathlib import Path
from typing import Any, cast

from .compute_transport import origin
from .events import encode, object_value
from .installation_enrollment import Enrollment
from .installation_pki import leaf


class EnrollmentServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], root: Path) -> None:
        self.enrollment = Enrollment(root)
        self.slots = threading.BoundedSemaphore(4)
        state = object_value(json.loads((root / "enrollment.json").read_bytes()))
        installation = state["installation_id"]
        leaf(
            root / "listener",
            root / "issuer",
            name="server",
            uri="spiffe://drp.local/advance-screening/enrollment/" + installation,
            server_name=origin({**state, "url": state["enrollment_url"]})[0],
        )
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(
            str(root / "listener/server.crt"), str(root / "listener/server.key")
        )
        super().__init__(address, EnrollmentHandler)

    def get_request(self) -> tuple[ssl.SSLSocket, Any]:
        raw, address = super().get_request()
        raw.settimeout(10)
        try:
            return (
                self.context.wrap_socket(
                    raw, server_side=True, do_handshake_on_connect=False
                ),
                address,
            )
        except (OSError, ValueError):
            raw.close()
            raise

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except (OSError, RuntimeError):
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        logging.getLogger(__name__).warning("installation_connection_failed")


class EnrollmentHandler(http.server.BaseHTTPRequestHandler):
    @property
    def installation(self) -> EnrollmentServer:
        return cast(EnrollmentServer, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        """Do not log enrollment tokens, CSRs, headers or certificate bodies."""

    def reply(self, status: int, value: dict[str, Any]) -> None:
        raw = encode(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def do_POST(self) -> None:
        if (
            self.path != "/v1/enroll"
            or self.headers.get("Transfer-Encoding") is not None
            or len(self.headers.get_all("Content-Length", [])) != 1
        ):
            self.reply(400, {"code": "INSTALL_REQUEST_REJECTED"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32768:
                raise ValueError("INSTALL_REQUEST_SIZE")
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("INSTALL_REQUEST_SIZE")
            value = object_value(json.loads(body))
            if set(value) != {"server_csr", "agent_csr"}:
                raise ValueError("INSTALL_REQUEST_FIELDS")
            authorization = self.headers.get("Authorization", "")
            if not authorization.startswith("Bearer ") or len(authorization) > 256:
                raise ValueError("INSTALL_AUTH_REJECTED")
            receipt = self.installation.enrollment.enroll(
                authorization.removeprefix("Bearer "),
                value["server_csr"].encode(),
                value["agent_csr"].encode(),
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.reply(403, {"code": "INSTALL_ENROLLMENT_REJECTED"})
            return
        self.reply(200, receipt)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18191)
    args = parser.parse_args()
    with EnrollmentServer((args.listen, args.port), args.root) as server:
        server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()
