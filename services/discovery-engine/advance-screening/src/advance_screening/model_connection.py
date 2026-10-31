"""Read one atomic own descriptor without stale or local fallback."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from .events import object_value
from .model_runtime import ModelUnavailable

FIELDS = {
    "owner",
    "transport",
    "model_digest",
    "installation_id",
    "url",
    "identity_source",
    "environment",
    "trust_domain",
    "host",
    "port",
}


def public(value: dict[str, Any]) -> dict[str, Any]:
    """Persist only transport fields, never inline secrets or unknown additions."""
    return {key: member for key, member in value.items() if key in FIELDS}


def raw(root: Path) -> bytes:
    """Bounded single-open bytes for both the runtime reader and owner handover."""
    try:
        descriptor = os.open(
            root / "connection.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 65536:
                raise ValueError
            value = stream.read(65537)
        if len(value) > 65536:
            raise ValueError
        return value
    except OSError:
        raise ModelUnavailable(
            "ASC_QWEN_CONNECTION_CONFIGURATION_UNAVAILABLE"
        ) from None
    except ValueError:
        raise ModelUnavailable("ASC_QWEN_CONNECTION_CONFIGURATION_INVALID") from None


def read(root: Path) -> dict[str, Any]:
    """One file open observes one complete generation, never a cached pathname."""
    try:
        value = object_value(json.loads(raw(root)))
        if value.get("owner") != "advance-screening":
            raise ValueError
        return value
    except OSError:
        raise ModelUnavailable(
            "ASC_QWEN_CONNECTION_CONFIGURATION_UNAVAILABLE"
        ) from None
    except (ValueError, TypeError):
        raise ModelUnavailable("ASC_QWEN_CONNECTION_CONFIGURATION_INVALID") from None
