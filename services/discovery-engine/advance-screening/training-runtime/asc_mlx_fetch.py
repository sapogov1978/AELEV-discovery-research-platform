"""Fetch pinned original weights with the locked Hub/Xet client, not a model API."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from huggingface_hub import hf_hub_download


def fetch(root: Path, metadata_only: bool = False) -> None:
    manifest = json.loads(Path(__file__).with_name("source-lock.json").read_text())
    directory = root / "source"
    directory.mkdir(exist_ok=True)
    if directory.is_symlink():
        raise ValueError("ASC_MLX_SOURCE_DIRECTORY_SYMLINK")
    for row in sorted(
        manifest["files"],
        key=lambda row: (row["file"].endswith(".safetensors"), row["file"]),
    ):
        name = row["file"]
        if metadata_only and name.endswith(".safetensors"):
            continue
        if Path(name).name != name or name in {"", ".", ".."}:
            raise ValueError("ASC_MLX_SOURCE_FILENAME_INVALID")
        target = directory / name
        if target.is_symlink():
            raise ValueError("ASC_MLX_SOURCE_FILE_SYMLINK")
        print(json.dumps({"event": "mlx_source_fetch", "file": name}), flush=True)
        if not target.exists():
            hf_hub_download(
                manifest["repository"],
                name,
                revision=manifest["revision"],
                local_dir=directory,
                token=False,
            )
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if target.stat().st_size != row["bytes"] or digest != row["sha256"]:
            raise ValueError("ASC_MLX_SOURCE_DIGEST_MISMATCH")
        print(json.dumps({"event": "mlx_source_verified", "file": name}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    fetch(args.root, args.metadata_only)
