"""Durable owner file delivery; no TLS, model or contract imports."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
    """Persist before acknowledgement; refuse a symlink anywhere below root."""
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("ASC_INSTALL_SYMLINK_FORBIDDEN")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".installation-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)
