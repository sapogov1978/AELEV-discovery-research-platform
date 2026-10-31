"""Generate a review-only or positive-score stand release from pinned sources."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .binary_profile import SYSTEM
from .events import digest, encode
from .relevance_profile import POLICY
from .relevance_profile import SYSTEM as RELEVANCE_SYSTEM


def release(
    source: dict[str, Any], installed: dict[str, Any], *, stand_heuristic: bool = False
) -> dict[str, Any]:
    model = source["models"][0]
    if (
        installed.get("owner") != "advance-screening"
        or installed.get("model_digest") != model["sha256"]
        or model["base_model"] != "Qwen/Qwen3-8B"
    ):
        raise ValueError("ASC_QWEN_RELEASE_SOURCE_MISMATCH")
    result = {
        "schema_version": "QWEN3_SITE_V3" if stand_heuristic else "QWEN3_SITE_V1",
        "owner": "advance-screening",
        "model": "Qwen/Qwen3-8B",
        "model_ref": "Qwen/Qwen3-8B@" + source["learning_policy"]["base_revision"],
        "model_sha256": model["sha256"],
        "engine_sha256": installed["binary_digest"],
        "source_lock_digest": digest(encode(source)),
        "prompt_digest": digest(
            (RELEVANCE_SYSTEM if stand_heuristic else SYSTEM).encode()
        ),
        "admission": "STAND_HEURISTIC" if stand_heuristic else "REVIEW_ONLY",
        "context_tokens": 4096,
        "sampling": model["sampling"],
    }
    if stand_heuristic:
        result["routing_policy"] = dict(POLICY)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stand-heuristic", action="store_true")
    arguments = parser.parse_args()
    source = json.loads(
        (Path(__file__).resolve().parents[2] / "model-lock.json").read_text()
    )
    installed = json.loads((arguments.host_root / "config.json").read_text())
    package = release(source, installed, stand_heuristic=arguments.stand_heuristic)
    raw = encode(package)
    path = arguments.output
    if path.exists() and path.read_bytes() != raw:
        raise ValueError("ASC_QWEN_RELEASE_EXISTS_WITH_OTHER_BYTES")
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    sys.stdout.write(
        json.dumps({"digest": digest(raw), "admission": package["admission"]}) + "\n"
    )


if __name__ == "__main__":
    main()
