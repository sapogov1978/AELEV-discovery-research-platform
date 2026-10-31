"""Describe and verify this immutable release before migration or SQL work."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from alembic.script import ScriptDirectory

SCHEMA_HEAD = "20261014_0007"
ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Release:
    head: str
    migrations_sha256: str


@lru_cache(maxsize=1)
def release() -> Release:
    """Reject mixed code/migrations; never run DDL or contact a database."""
    directory = ROOT / "alembic"
    if ScriptDirectory(str(directory)).get_heads() != [SCHEMA_HEAD]:
        raise RuntimeError("PMS_RELEASE_SCHEMA_MISMATCH")
    hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((directory / "versions").glob("*.py"))
    }
    digest = hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return Release(SCHEMA_HEAD, digest)


if __name__ == "__main__":
    sys.stdout.write(json.dumps(asdict(release()), sort_keys=True) + "\n")
