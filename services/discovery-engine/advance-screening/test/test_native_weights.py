"""Small immutable fixtures exercise the same streaming base-weight transport."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening import native_weights
from advance_screening.native_weights import (
    CHUNK_BYTES,
    NativeWeights,
    import_model,
    record,
)
from advance_screening.training_protocol import write


def model(raw: bytes) -> dict[str, Any]:
    return {
        "repository": "Qwen/software-fixture",
        "revision": "fixed-fixture",
        "file": "fixture.gguf",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def test_import_is_streamed_idempotent_and_preserves_original(tmp_path: Path) -> None:
    raw = b"GGUF" + b"fixture" * 19
    source = tmp_path / "original.gguf"
    source.write_bytes(raw)
    before = source.stat()
    metadata = model(raw)
    directory = tmp_path / "weights"
    path = import_model(metadata, directory, source)
    assert path.read_bytes() == raw and source.read_bytes() == raw
    assert source.stat().st_mtime_ns == before.st_mtime_ns
    assert import_model(metadata, directory, source) == path
    assert (
        record(directory, tmp_path / "manifest.json", metadata).info()["model"]
        == metadata
    )


def test_known_partial_resumes_but_unknown_bytes_are_preserved(tmp_path: Path) -> None:
    raw = b"GGUFimmutable fixture"
    source = tmp_path / "original.gguf"
    source.write_bytes(raw)
    metadata = model(raw)
    directory = tmp_path / "weights"
    directory.mkdir()
    partial = directory / "fixture.gguf.installation-partial"
    partial.write_bytes(raw[:7])
    with pytest.raises(ValueError, match="UNKNOWN_MODEL_PARTIAL"):
        import_model(metadata, directory, source)
    assert partial.read_bytes() == raw[:7]
    write(directory / "fixture.gguf.download.json", metadata)
    assert import_model(metadata, directory, source).read_bytes() == raw


def test_wrong_published_file_is_never_overwritten(tmp_path: Path) -> None:
    raw = b"GGUFimmutable fixture"
    source = tmp_path / "source.gguf"
    source.write_bytes(raw)
    directory = tmp_path / "weights"
    directory.mkdir()
    target = directory / "fixture.gguf"
    target.write_bytes(b"unknown bytes")
    with pytest.raises(ValueError, match="EXISTING_MODEL_PRESERVED"):
        import_model(model(raw), directory, source)
    assert target.read_bytes() == b"unknown bytes"


def test_full_corrupt_partial_is_archived_before_a_new_copy(tmp_path: Path) -> None:
    raw = b"GGUFimmutable fixture"
    metadata = model(raw)
    source = tmp_path / "source.gguf"
    source.write_bytes(raw)
    directory = tmp_path / "weights"
    directory.mkdir()
    write(directory / "fixture.gguf.download.json", metadata)
    (directory / "fixture.gguf.installation-partial").write_bytes(b"x" * len(raw))
    assert import_model(metadata, directory, source).read_bytes() == raw
    assert next((directory / "interrupted").iterdir()).read_bytes() == b"x" * len(raw)


def test_chunk_reader_has_fixed_identity_and_refuses_post_open_change(
    tmp_path: Path,
) -> None:
    raw = b"GGUF" + b"x" * (CHUNK_BYTES + 9)
    source = tmp_path / "original.gguf"
    source.write_bytes(raw)
    metadata = model(raw)
    directory = tmp_path / "weights"
    path = import_model(metadata, directory, source)
    store = record(directory, tmp_path / "manifest.json", metadata)
    assert store.chunk(0) == raw[:CHUNK_BYTES]
    assert store.chunk(CHUNK_BYTES) == raw[CHUNK_BYTES:]
    with pytest.raises(ValueError, match="OFFSET_INVALID"):
        store.chunk(len(raw))
    path.write_bytes(raw[:-1] + b"y")
    with pytest.raises(ValueError, match="MODEL_CHANGED"):
        store.chunk(0)
    with pytest.raises(ValueError, match="DIGEST_INVALID"):
        NativeWeights(directory, tmp_path / "manifest.json", metadata)


def test_copy_flushes_dirty_pages_before_the_whole_file_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = b"GGUFbounded file-cache fixture"
    source = tmp_path / "original.gguf"
    source.write_bytes(raw)
    monkeypatch.setattr(native_weights, "WRITEBACK_BYTES", 4)
    original = native_weights.os.fsync
    calls = Mock(wraps=original)
    monkeypatch.setattr(native_weights.os, "fsync", calls)
    advise = Mock()
    monkeypatch.setattr(native_weights.os, "posix_fadvise", advise, raising=False)
    monkeypatch.setattr(native_weights.os, "POSIX_FADV_DONTNEED", 4, raising=False)
    assert import_model(model(raw), tmp_path / "weights", source).read_bytes() == raw
    assert calls.call_count >= 3
    assert advise.call_count == 2
