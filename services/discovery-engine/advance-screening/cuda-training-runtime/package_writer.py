"""Build-time extraction of only the canonical engine's GGUF writer."""

from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path


def package(work: Path, destination: Path) -> None:
    model = json.loads((work / "model-lock.json").read_bytes())
    source = json.loads((work / "source-lock.json").read_bytes())
    archive = work / "engine.tar.gz"
    with archive.open("rb") as stream:
        if (
            hashlib.file_digest(stream, "sha256").hexdigest()
            != source["llama_cpp_source_sha256"]
        ):
            raise ValueError("ASC_CUDA_WRITER_ARCHIVE_INVALID")
    prefix = "llama.cpp-" + model["llama_cpp_revision"] + "/gguf-py/"
    destination.mkdir(mode=0o755)
    with tarfile.open(archive) as stream:
        for member in stream.getmembers():
            if not member.name.startswith(prefix) or not member.isfile():
                continue
            name = member.name.removeprefix(prefix)
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("ASC_CUDA_WRITER_PATH_INVALID")
            data = stream.extractfile(member)
            if data is None or member.size > 4 * 1024**2:
                raise ValueError("ASC_CUDA_WRITER_SIZE_INVALID")
            target = destination / "gguf-py" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data.read())
    files = {
        str(path.relative_to(destination)): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(destination.rglob("*"))
        if path.is_file()
    }
    if "gguf-py/gguf/__init__.py" not in files:
        raise ValueError("ASC_CUDA_WRITER_MISSING")
    (destination / "writer-manifest.json").write_text(
        json.dumps(
            {
                "owner": "advance-screening",
                "revision": model["llama_cpp_revision"],
                "source_sha256": source["llama_cpp_source_sha256"],
                "files": files,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    package(Path("/work"), Path("/writer"))
