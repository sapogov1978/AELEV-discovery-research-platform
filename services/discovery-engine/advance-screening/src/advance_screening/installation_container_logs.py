"""Preserve the available stopped-container log stream before retirement."""

from __future__ import annotations

import http.client
import os
import re
import time
from pathlib import Path
from typing import Any

from .installation_container_api import Connection
from .installation_state_archive import archive_proof

MAX_BYTES = 128 * 1024**2
BLOCK = 1024**2


def capture(identifier: str, path: Path, *, deadline: float) -> dict[str, Any]:
    """Keep the raw Docker stdout/stderr framing; never print or decode payloads."""
    if (
        re.fullmatch(r"[a-f0-9]{64}", identifier) is None
        or not path.is_absolute()
        or path.name
        not in {"docker-logs-1.bin", "docker-logs-2.bin", "docker-logs-3.bin"}
        or any(parent.is_symlink() for parent in (path, *path.parents))
        or time.monotonic() >= deadline
    ):
        raise ValueError("ASC_INSTALL_CONTAINER_LOG_SCOPE_INVALID")
    client = Connection(
        "localhost", timeout=min(30, max(1, deadline - time.monotonic()))
    )
    try:
        client.request(
            "GET",
            "/v1.45/containers/"
            + identifier
            + "/logs?stdout=1&stderr=1&timestamps=1&tail=all",
        )
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("ASC_INSTALL_CONTAINER_LOG_UNAVAILABLE")
        descriptor = os.open(
            path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
        )
        total = 0
        with os.fdopen(descriptor, "wb") as stream:
            while True:
                if time.monotonic() >= deadline:
                    raise ValueError("ASC_INSTALL_CONTAINER_LOG_DEADLINE")
                block = response.read(BLOCK)
                if not block:
                    if response.length not in (None, 0):
                        raise ValueError("ASC_INSTALL_CONTAINER_LOG_UNCONFIRMED")
                    break
                total += len(block)
                if total > MAX_BYTES:
                    raise ValueError("ASC_INSTALL_CONTAINER_LOG_CAPACITY_EXCEEDED")
                stream.write(block)
            stream.flush()
            os.fsync(stream.fileno())
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return {
            "container_id": identifier,
            "format": "docker-logs-raw-stream",
            **archive_proof(path, deadline),
        }
    except (OSError, http.client.HTTPException):
        raise ValueError("ASC_INSTALL_CONTAINER_LOG_UNCONFIRMED") from None
    finally:
        client.close()
