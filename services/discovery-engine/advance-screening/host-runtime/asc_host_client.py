"""Bounded authenticated container-to-owner-native-runtime readiness probe."""

from __future__ import annotations

import http.client
import json
import socket
import sys
from pathlib import Path


class UnixConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        if sys.platform == "win32":
            raise ValueError("UNIX_CLIENT_REQUIRES_LINUX_CONTAINER")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/socket/model.sock")


def main() -> None:
    descriptor = json.loads(Path("/connection.json").read_text())
    if descriptor.get("owner") != "advance-screening":
        raise ValueError("CONNECTION_OWNER_INVALID")
    connection: http.client.HTTPConnection
    if descriptor["transport"] == "unix":
        connection = UnixConnection("localhost", timeout=10)
    elif (
        descriptor["transport"] == "desktop-loopback"
        and descriptor["host"] == "host.docker.internal"
    ):
        connection = http.client.HTTPConnection(
            descriptor["host"], descriptor["port"], timeout=10
        )
    else:
        raise ValueError("CONNECTION_TRANSPORT_INVALID")
    try:
        connection.request(
            "GET",
            "/v1/models",
            headers={"Authorization": "Bearer " + Path("/api.key").read_text().strip()},
        )
        response = connection.getresponse()
        data = json.loads(response.read(65536))
        if response.status != 200 or not data.get("data"):
            raise ValueError("MODEL_NOT_READY")
        sys.stdout.write(
            json.dumps(
                {
                    "state": "READY",
                    "backend": descriptor["backend"],
                    "model_digest": descriptor["model_digest"],
                    "admission": "NOT_GRANTED",
                    "processing_enabled": False,
                }
            )
            + "\n"
        )
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, http.client.HTTPException):
        sys.stdout.write(
            json.dumps({"state": "UNAVAILABLE", "processing_enabled": False}) + "\n"
        )
        raise SystemExit(1) from None
