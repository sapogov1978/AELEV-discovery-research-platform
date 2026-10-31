"""Bounded resumable weight transport using tiny immutable byte fixtures."""

import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from advance_screening import compute_bootstrap
from advance_screening.events import encode

RAW = b"immutable software fixture, not a model"
MODEL = {
    "file": "fixture.gguf",
    "repository": "Qwen/fixture",
    "revision": "fixture-revision",
    "bytes": len(RAW),
    "sha256": hashlib.sha256(RAW).hexdigest(),
}


def response(
    raw: bytes, status: int = 200, headers: dict[str, str] | None = None
) -> Mock:
    value = Mock(status=status, headers=headers or {})
    value.__enter__ = Mock(return_value=value)
    value.__exit__ = Mock(return_value=False)
    value.read.side_effect = [raw, b""]
    return value


def test_interrupted_download_resumes_only_a_verified_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = response(RAW[:7])
    first.read.side_effect = [RAW[:7], OSError("simulated connection loss")]
    second = response(
        RAW[7:], 206, {"Content-Range": f"bytes 7-{len(RAW) - 1}/{len(RAW)}"}
    )
    fetch = Mock(side_effect=[first, second])
    monkeypatch.setattr(compute_bootstrap.urllib.request, "urlopen", fetch)
    monkeypatch.setattr(compute_bootstrap.time, "sleep", Mock())
    result = compute_bootstrap.download_model(MODEL, tmp_path)
    assert result.read_bytes() == RAW
    assert fetch.call_args_list[1].args[0].get_header("Range") == "bytes=7-"
    assert compute_bootstrap.download_model(MODEL, tmp_path) == result
    assert fetch.call_count == 2


def test_ignored_range_preserves_partial_and_restarts_without_appending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "fixture.gguf.download.json").write_bytes(encode(MODEL))
    (tmp_path / "fixture.gguf.installation-partial").write_bytes(RAW[:5])
    monkeypatch.setattr(
        compute_bootstrap.urllib.request, "urlopen", Mock(return_value=response(RAW))
    )
    result = compute_bootstrap.download_model(MODEL, tmp_path)
    assert result.read_bytes() == RAW
    preserved = list((tmp_path / "interrupted").iterdir())
    assert len(preserved) == 1 and preserved[0].read_bytes() == RAW[:5]


def test_zero_length_owned_partial_is_recoverable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "fixture.gguf.download.json").write_bytes(encode(MODEL))
    (tmp_path / "fixture.gguf.installation-partial").touch()
    monkeypatch.setattr(
        compute_bootstrap.urllib.request, "urlopen", Mock(return_value=response(RAW))
    )
    assert compute_bootstrap.download_model(MODEL, tmp_path).read_bytes() == RAW


def test_invalid_range_is_bounded_and_does_not_append_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "fixture.gguf.download.json").write_bytes(encode(MODEL))
    partial = tmp_path / "fixture.gguf.installation-partial"
    partial.write_bytes(RAW[:5])
    fetch = Mock(return_value=response(RAW, 206, {"Content-Range": "wrong"}))
    monkeypatch.setattr(compute_bootstrap.urllib.request, "urlopen", fetch)
    monkeypatch.setattr(compute_bootstrap.time, "sleep", Mock())
    with pytest.raises(ValueError, match="DOWNLOAD_FAILED"):
        compute_bootstrap.download_model(MODEL, tmp_path)
    assert fetch.call_count == 3
    assert partial.read_bytes() == RAW[:5]


def test_unknown_partial_or_wrong_complete_model_is_not_adopted(tmp_path: Path) -> None:
    partial = tmp_path / "fixture.gguf.installation-partial"
    partial.write_bytes(b"unknown bytes")
    with pytest.raises(ValueError, match="UNKNOWN_PARTIAL_PRESERVED"):
        compute_bootstrap.download_model(MODEL, tmp_path)
    assert partial.read_bytes() == b"unknown bytes"
    final = tmp_path / "fixture.gguf"
    final.write_bytes(b"not the selected weights")
    with pytest.raises(ValueError, match="EXISTING_MODEL_DIFFERS"):
        compute_bootstrap.download_model(MODEL, tmp_path)
    assert final.read_bytes() == b"not the selected weights"
