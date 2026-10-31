"""Temporary pinned-trust HTTPS delivery after compute artifacts are prepared."""

from __future__ import annotations

import argparse
import http.client
import http.server
import json
import logging
import ssl
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

from .events import object_value
from .installation_bootstrap_channel import (
    LIMIT,
    PATH,
    Exchange,
    Provider,
    claim,
    endpoint,
    validate_invitation,
)
from .installation_identity_import import decode
from .installation_journal import reason
from .installation_material import existing
from .json_codec import encode

CONNECTION_RETRY_CODES = frozenset(
    {
        "ASC_INSTALL_COMPUTE_SPIRE_IDENTITY_NOT_READY",
        "ASC_INSTALL_COMPUTE_TIMEOUT",
        "ASC_INSTALL_COMPUTE_CONNECTION_REFUSED",
        "ASC_INSTALL_COMPUTE_CONNECTION_INTERRUPTED",
        "ASC_INSTALL_COMPUTE_TRANSPORT_ERROR",
        "ASC_INSTALL_COMPUTE_RUNTIME_BUSY",
        "ASC_INSTALL_COMPUTE_RUNTIME_NOT_READY",
        "ASC_INSTALL_COMPUTE_UPSTREAM_UNAVAILABLE",
    }
)


class Server(http.server.ThreadingHTTPServer):
    """No CA generation, runtime registration, arbitrary paths or proxying."""

    daemon_threads = False
    block_on_close = True

    def __init__(
        self,
        address: tuple[str, int],
        exchange: Exchange,
        provider: Provider,
        certificate: Path,
        key: Path,
    ) -> None:
        self.exchange = exchange
        self.provider = provider
        self.slots = threading.BoundedSemaphore(2)
        # Reject unsafe key files before SSL reads them; no self-signed fallback.
        existing(key, 0o600)
        if certificate.is_symlink():
            raise ValueError("ASC_INSTALL_BOOTSTRAP_TLS_INVALID")
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(str(certificate), str(key))
        super().__init__(address, Handler)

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
        logging.getLogger(__name__).warning("bootstrap_connection_failed")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        """Never log headers, codes, requests or bootstrap bytes."""

    def reply(self, status: int, body: dict[str, Any]) -> None:
        raw = encode(body)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)

    def do_POST(self) -> None:
        server = cast(Server, self.server)
        try:
            if (
                self.path != PATH
                or self.headers.get("Transfer-Encoding") is not None
                or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("Authorization", [])) != 1
                or self.headers.get_all("Content-Type", []) != ["application/json"]
                or self.headers.get("Expect") is not None
            ):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_REQUEST_INVALID")
            length = self.headers.get("Content-Length", "")
            if (
                not length.isascii()
                or not length.isdecimal()
                or not 0 < int(length) <= 2048
            ):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_REQUEST_INVALID")
            raw = self.rfile.read(int(length))
            authorization = self.headers.get("Authorization", "")
            if len(raw) != int(length) or not authorization.startswith("Bearer "):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_REQUEST_INVALID")
            package = server.exchange.receive(
                authorization.removeprefix("Bearer "),
                object_value(json.loads(raw)),
                server.provider,
            )
        except (OSError, ValueError, TypeError, KeyError) as error:
            logging.getLogger(__name__).warning(json.dumps({"code": reason(error)}))
            self.reply(403, {"code": "ASC_INSTALL_BOOTSTRAP_REJECTED"})
            return
        # COMPLETE was fsynced before this write; a disconnect cannot renew it.
        self.reply(200, package)


def fetch(
    invitation: dict[str, Any], installation: str, request: dict[str, Any]
) -> dict[str, Any]:
    """Bounded retries use exactly the same invitation, node and claim UUID."""
    validate_invitation(invitation, installation, request)
    try:
        context = ssl.create_default_context(cadata=invitation["ca_certificate"])
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        host, port = endpoint(invitation)
        for attempt in range(3):
            connection = http.client.HTTPSConnection(
                host, port, context=context, timeout=180
            )
            try:
                connection.request(
                    "POST",
                    PATH,
                    encode(claim(invitation)),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + invitation["code"],
                    },
                )
                response = connection.getresponse()
                raw = response.read(LIMIT + 1)
                if (
                    response.status != 200
                    or len(raw) > LIMIT
                    or response.getheader("Content-Type") != "application/json"
                ):
                    raise ValueError("ASC_INSTALL_BOOTSTRAP_REJECTED")
                package = object_value(json.loads(raw))
                decode(package, request)
                return package
            except ssl.SSLError:
                raise ValueError("ASC_INSTALL_BOOTSTRAP_TLS_REJECTED") from None
            except (OSError, http.client.HTTPException):
                if attempt == 2:
                    raise ValueError("ASC_INSTALL_BOOTSTRAP_UNAVAILABLE") from None
                time.sleep(attempt + 1)
            finally:
                connection.close()
    except ssl.SSLError:
        raise ValueError("ASC_INSTALL_BOOTSTRAP_TLS_REJECTED") from None
    raise ValueError("ASC_INSTALL_BOOTSTRAP_UNAVAILABLE")


def serve(server: Server, connect: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Finish this installation without blocking lost-response bootstrap retries.

    Only the existing connector writes configuration and journals the effect.
    Expiry or revocation stops new attempts, not an already submitted operation;
    its exact result must still be observed, never killed or blindly repeated.
    """
    pending: Future[dict[str, Any]] | None = None
    result: dict[str, Any] | None = None
    last_error: ValueError | None = None
    retry_at = 0.0
    attempts = 0
    server.timeout = 0.5
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="asc-connect") as pool:
        while True:
            if pending is not None and pending.done():
                try:
                    result = pending.result()
                except ValueError as error:
                    code = reason(error)
                    if code not in CONNECTION_RETRY_CODES:
                        raise
                    last_error = error
                    retry_at = time.monotonic() + (2, 5, 10, 30)[min(attempts - 1, 3)]
                    logging.getLogger(__name__).info(
                        "%s",
                        json.dumps(
                            {
                                "phase": "compute-connect",
                                "code": code,
                                "state": "WAITING_FOR_APPROVED_ENDPOINT",
                            }
                        ),
                    )
                pending = None
            with server.exchange.locked():
                invitation = server.exchange.invitation()
                state = server.exchange.state(invitation)
                active = not state["revoked"] and time.time() < invitation["expires_at"]
                if (
                    active
                    and state["phase"] == "COMPLETE"
                    and result is None
                    and pending is None
                    and time.monotonic() >= retry_at
                ):
                    # Submission is ordered against revoke by the same lock.
                    # Never hold it during helper observation or TLS traffic.
                    attempts += 1
                    pending = pool.submit(connect)
            if not active:
                break
            # A caller retrying an already-issued bootstrap must not wait for
            # SQL/mTLS/helper observation in the connector thread.
            server.handle_request()
        if pending is not None:
            result = pending.result()
    if result is None:
        raise last_error or ValueError("ASC_INSTALL_BOOTSTRAP_CONNECTION_UNCONFIRMED")
    return result


def main() -> None:
    """Run only the approved source operator, with no secrets on the command line."""
    from .installation_bootstrap_source import Source
    from .installation_docker import Docker
    from .installation_journal import load
    from .installation_plan import Plan

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "serve", "revoke"))
    parser.add_argument("--configuration", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        config = object_value(load(args.configuration, 262144))
        fields = {
            "plan",
            "daemon_id",
            "url",
            "trust_file",
            "certificate_file",
            "key_file",
            "listen",
            "port",
            "lifetime",
        }
        if set(config) not in (fields, fields | {"recovery_image"}):
            raise ValueError("ASC_INSTALL_BOOTSTRAP_CONFIGURATION_INVALID")
        if "recovery_image" in config:
            import re

            if (
                not isinstance(config["recovery_image"], str)
                or re.fullmatch(
                    r"[^\s@]+@sha256:[a-f0-9]{64}", config["recovery_image"]
                )
                is None
            ):
                raise ValueError("ASC_INSTALL_RECOVERY_PINNED_IMAGE_REQUIRED")
        plan = Plan.model_validate(config["plan"])
        docker = Docker(plan.control.project, plan.installation_id, config["daemon_id"])
        source = Source(plan, docker, config["daemon_id"], args.root / "provider")
        exchange = Exchange(args.root / "channel", plan.installation_id, source.request)
        if args.action == "revoke":
            exchange.revoke()
        else:
            exchange.initialize(
                config["url"],
                Path(config["trust_file"]).read_text(),
                config["lifetime"],
            )
            from .installation_handover import preserve

            preserve(
                exchange.root / "compute-request.json",
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "plan": plan.public(),
                    "bootstrap_channel": exchange.invitation(),
                    **(
                        {"recovery_image": config["recovery_image"]}
                        if "recovery_image" in config
                        else {}
                    ),
                },
            )
            if args.action == "serve":
                from .installation_compute_connect_operator import run as connect

                # Keep the original control scope. Source's per-node project
                # owns bootstrap issuance only, not the installed consumers.
                request = {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "action": "compute-connect",
                    "plan": plan.public(),
                    "operation_id": exchange.invitation()["claim_id"],
                }

                def connected() -> dict[str, Any]:
                    result = connect(
                        request, docker, config["daemon_id"], args.root / "connection"
                    )
                    preserve(exchange.root / "connection-result.json", result)
                    logging.getLogger(__name__).info(
                        "ASC_INSTALL_COMPUTE_CONNECTION_APPLIED"
                    )
                    return result

                with Server(
                    (config["listen"], config["port"]),
                    exchange,
                    source,
                    Path(config["certificate_file"]),
                    Path(config["key_file"]),
                ) as server:
                    serve(server, connected)
        logging.getLogger(__name__).info("ASC_INSTALL_BOOTSTRAP_OPERATOR_COMPLETE")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
