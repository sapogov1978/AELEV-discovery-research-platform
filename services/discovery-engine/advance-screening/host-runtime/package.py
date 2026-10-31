"""Create the host package in Docker; never execute host installation here."""

import hashlib
import json
import shutil
import tarfile
from pathlib import Path

work = Path("/work")
destination = Path("/out")
destination.mkdir()
lock = json.loads((work / "model-lock.json").read_text())
source = json.loads((work / "source-lock.json").read_text())
archive = work / "engine.tar.gz"
with archive.open("rb") as archive_stream:
    if (
        hashlib.file_digest(archive_stream, "sha256").hexdigest()
        != source["llama_cpp_source_sha256"]
    ):
        raise ValueError("ENGINE_ARCHIVE_DIGEST_MISMATCH")
with tarfile.open(archive) as tar_stream:
    tar_stream.extractall(destination / "source", filter="data")
(destination / "source" / ("llama.cpp-" + lock["llama_cpp_revision"])).rename(
    destination / "engine"
)
(destination / "source").rmdir()
for path in work.glob("asc_host_*.py"):
    shutil.copyfile(path, destination / path.name)
for name in ("model-lock.json", "source-lock.json"):
    shutil.copyfile(work / name, destination / name)
training = destination / "training-runtime"
training.mkdir()
for path in (work / "training-runtime").iterdir():
    if path.is_file() and (path.suffix in {".py", ".json", ".toml", ".lock", ".md"}):
        shutil.copyfile(path, training / path.name)
shutil.copytree(work / "native-source", destination / "src")
files = {
    str(path.relative_to(destination)): hashlib.sha256(path.read_bytes()).hexdigest()
    for path in sorted(destination.rglob("*"))
    if path.is_file()
}
(destination / "package.json").write_text(
    json.dumps(
        {"owner": "advance-screening", "schema_version": 1, "files": files},
        sort_keys=True,
    )
)
