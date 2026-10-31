"""Generate the training-source inventory from the canonical selected base."""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BASE_LOCK = ROOT / "model-lock.json"
OUTPUT = Path(__file__).with_name("source-lock.json")
METADATA = frozenset(
    {
        "config.json",
        "generation_config.json",
        "model.safetensors.index.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.json",
        "merges.txt",
    }
)


def generate(base_bytes: bytes) -> dict[str, Any]:
    base = json.loads(base_bytes)["learning_policy"]
    repository, revision = base["base_repository"], base["base_revision"]
    if repository != "Qwen/Qwen3-8B" or re.fullmatch(r"[a-f0-9]{40}", revision) is None:
        raise ValueError("ASC_TRAINING_BASE_SOURCE_INVALID")
    with urllib.request.urlopen(
        f"https://huggingface.co/api/models/{repository}/revision/{revision}?blobs=true",
        timeout=30,
    ) as response:
        upstream = json.load(response)
    if upstream["sha"] != revision:
        raise ValueError("ASC_TRAINING_BASE_REVISION_MISMATCH")
    files: list[dict[str, Any]] = []
    for row in sorted(upstream["siblings"], key=lambda row: row["rfilename"]):
        name = row["rfilename"]
        if name not in METADATA and not re.fullmatch(
            r"model-\d{5}-of-\d{5}\.safetensors", name
        ):
            continue
        if row.get("lfs"):
            size, sha = row["lfs"]["size"], row["lfs"]["sha256"]
            if size != row["size"] or re.fullmatch(r"[a-f0-9]{64}", sha) is None:
                raise ValueError("ASC_TRAINING_LFS_METADATA_INVALID")
        else:
            with urllib.request.urlopen(
                f"https://huggingface.co/{repository}/resolve/{revision}/{name}",
                timeout=30,
            ) as response:
                content = response.read(16_777_217)
            size = len(content)
            if size != row["size"] or size > 16_777_216:
                raise ValueError("ASC_TRAINING_METADATA_SIZE_INVALID")
            git_blob = hashlib.sha1(
                f"blob {size}\0".encode() + content, usedforsecurity=False
            ).hexdigest()
            if git_blob != row["blobId"]:
                raise ValueError("ASC_TRAINING_GIT_BLOB_MISMATCH")
            sha = hashlib.sha256(content).hexdigest()
        files.append({"file": name, "bytes": size, "sha256": sha})
    if not METADATA.issubset({row["file"] for row in files}):
        raise ValueError("ASC_TRAINING_METADATA_MISSING")
    return {
        "schema_version": 1,
        "generated_by": "training-runtime/prepare_source_lock.py",
        "owner": "advance-screening",
        "base_lock_sha256": hashlib.sha256(base_bytes).hexdigest(),
        "repository": repository,
        "revision": revision,
        "files": files,
    }


if __name__ == "__main__":
    manifest = generate(BASE_LOCK.read_bytes())
    OUTPUT.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
