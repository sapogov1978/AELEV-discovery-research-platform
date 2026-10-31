"""Canonical owner JSON bytes without importing contract validation."""

from __future__ import annotations

import json


def encode(value: object) -> bytes:
    """Preserve the existing exact event and technical-journal encoding."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
