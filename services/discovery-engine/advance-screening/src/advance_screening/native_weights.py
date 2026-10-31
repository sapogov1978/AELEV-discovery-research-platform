"""Immutable base weights in the owned compute volume; bounded cache reads."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from .training_protocol import OWNER, read, write

CHUNK_BYTES = 4 * 1024**2
WRITEBACK_BYTES = 16 * 1024**2
MODEL_FIELDS = ("repository", "revision", "file", "bytes", "sha256")


def projection(model: dict[str, Any]) -> dict[str, Any]:
    value = {key: model[key] for key in MODEL_FIELDS}
    if (
        not isinstance(value["file"], str)
        or Path(value["file"]).name != value["file"]
        or value["file"] in {"", ".", ".."}
        or type(value["bytes"]) is not int
        or not 4 <= value["bytes"] <= 16 * 1024**3
        or not isinstance(value["sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) is None
    ):
        raise ValueError("ASC_NATIVE_MODEL_IDENTITY_INVALID")
    return value


def snapshot(value: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def verified(path: Path, model: dict[str, Any]) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != model["bytes"]:
        return False
    with path.open("rb") as stream:
        before = snapshot(os.fstat(stream.fileno()))
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return digest == model["sha256"] and before == snapshot(
            os.fstat(stream.fileno())
        ) == snapshot(path.stat())


def publish(partial: Path, target: Path) -> None:
    os.replace(partial, target)
    descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def import_model(model: dict[str, Any], directory: Path, source: Path) -> Path:
    """Caller holds the compute weight lock; never change the original cache."""
    expected = projection(model)
    if any(
        p.is_symlink() for p in (directory, *directory.parents, source, *source.parents)
    ):
        raise ValueError("ASC_NATIVE_MODEL_SYMLINK_FORBIDDEN")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / expected["file"]
    if target.exists():
        if verified(target, expected):
            return target
        raise ValueError("ASC_NATIVE_EXISTING_MODEL_PRESERVED")
    marker = directory / (expected["file"] + ".download.json")
    partial = directory / (expected["file"] + ".installation-partial")
    if marker.exists():
        if read(marker) != expected:
            raise ValueError("ASC_NATIVE_MODEL_DOWNLOAD_SCOPE_CHANGED")
    else:
        if partial.exists() or partial.is_symlink():
            raise ValueError("ASC_NATIVE_UNKNOWN_MODEL_PARTIAL_PRESERVED")
        write(marker, expected, immutable=True)
    if partial.is_symlink():
        raise ValueError("ASC_NATIVE_MODEL_SYMLINK_FORBIDDEN")
    if partial.exists() and not partial.is_file():
        raise ValueError("ASC_NATIVE_MODEL_PARTIAL_INVALID")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset == expected["bytes"] and verified(partial, expected):
        publish(partial, target)
        return target
    if offset >= expected["bytes"]:
        rejected = directory / "interrupted"
        rejected.mkdir(mode=0o700, exist_ok=True)
        if rejected.is_symlink() or len(list(rejected.iterdir())) >= 3:
            raise ValueError("ASC_NATIVE_MODEL_IMPORT_ATTEMPTS_EXHAUSTED")
        partial.replace(rejected / (str(uuid.uuid4()) + ".partial"))
        offset = 0
    if shutil.disk_usage(directory).free < expected["bytes"] - offset + 64 * 1024**2:
        raise ValueError("ASC_NATIVE_MODEL_DISK_UNAVAILABLE")
    if not source.is_file():
        raise ValueError("ASC_NATIVE_MODEL_SOURCE_INVALID")
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as incoming:
        info = os.fstat(incoming.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected["bytes"]:
            raise ValueError("ASC_NATIVE_MODEL_SOURCE_INVALID")
        before = snapshot(info)
        incoming.seek(offset)
        synced = offset
        with partial.open("ab" if partial.exists() else "xb") as output:
            while block := incoming.read(1024**2):
                offset += len(block)
                if offset > expected["bytes"]:
                    raise ValueError("ASC_NATIVE_MODEL_SOURCE_CHANGED")
                output.write(block)
                if offset - synced >= WRITEBACK_BYTES:
                    output.flush()
                    os.fsync(output.fileno())
                    # Dirty file cache cannot always be reclaimed under a
                    # small cgroup limit. Advice affects only this copied file.
                    advise = cast(
                        Callable[[int, int, int, int], None] | None,
                        getattr(os, "posix_fadvise", None),
                    )
                    hint = cast(int | None, getattr(os, "POSIX_FADV_DONTNEED", None))
                    if advise is not None and hint is not None:
                        with contextlib.suppress(OSError):
                            advise(incoming.fileno(), synced, offset - synced, hint)
                            advise(output.fileno(), synced, offset - synced, hint)
                    synced = offset
            output.flush()
            os.fsync(output.fileno())
        if before != snapshot(os.fstat(incoming.fileno())) or before != snapshot(
            source.stat()
        ):
            raise ValueError("ASC_NATIVE_MODEL_SOURCE_CHANGED")
    if not verified(partial, expected):
        raise ValueError("ASC_NATIVE_MODEL_DIGEST_INVALID")
    publish(partial, target)
    return target


class NativeWeights:
    """Only the installed file is readable; requests cannot select a path."""

    def __init__(self, directory: Path, manifest: Path, model: dict[str, Any]) -> None:
        self.model = projection(model)
        expected = {"owner": OWNER, "schema_version": 1, "model": self.model}
        if read(manifest, limit=65536) != expected:
            raise ValueError("ASC_NATIVE_MODEL_MANIFEST_CHANGED")
        self.path = directory / self.model["file"]
        if any(p.is_symlink() for p in (self.path, *self.path.parents)) or not verified(
            self.path, self.model
        ):
            raise ValueError("ASC_NATIVE_MODEL_DIGEST_INVALID")
        self.snapshot = snapshot(self.path.stat())

    def info(self) -> dict[str, Any]:
        if self.path.is_symlink() or snapshot(self.path.stat()) != self.snapshot:
            raise ValueError("ASC_NATIVE_MODEL_CHANGED")
        return {"owner": OWNER, "model": self.model, "chunk_bytes": CHUNK_BYTES}

    def chunk(self, offset: int) -> bytes:
        if type(offset) is not int or not 0 <= offset < self.model["bytes"]:
            raise ValueError("ASC_NATIVE_MODEL_OFFSET_INVALID")
        self.info()
        descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            if snapshot(os.fstat(stream.fileno())) != self.snapshot:
                raise ValueError("ASC_NATIVE_MODEL_CHANGED")
            stream.seek(offset)
            raw = stream.read(min(CHUNK_BYTES, self.model["bytes"] - offset))
            if snapshot(os.fstat(stream.fileno())) != self.snapshot:
                raise ValueError("ASC_NATIVE_MODEL_CHANGED")
        self.info()
        return raw


def record(directory: Path, manifest: Path, model: dict[str, Any]) -> NativeWeights:
    """Commit identity only after all persisted bytes pass the selected hash."""
    value = projection(model)
    path = directory / value["file"]
    if not verified(path, value):
        raise ValueError("ASC_NATIVE_MODEL_DIGEST_INVALID")
    if manifest.exists() and read(manifest) != {
        "owner": OWNER,
        "schema_version": 1,
        "model": value,
    }:
        raise ValueError("ASC_NATIVE_MODEL_MANIFEST_CHANGED")
    write(
        manifest, {"owner": OWNER, "schema_version": 1, "model": value}, immutable=True
    )
    # The model file is public data, but no runtime peer should write it.
    if path.stat().st_mode & 0o022:
        raise ValueError("ASC_NATIVE_MODEL_PERMISSIONS_INVALID")
    return NativeWeights(directory, manifest, model)
