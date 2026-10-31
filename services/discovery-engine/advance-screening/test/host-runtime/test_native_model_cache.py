"""Native cache restoration uses the bounded authenticated Docker endpoint."""

from __future__ import annotations

import hashlib
import platform
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts
import asc_host_native_bridge as bridge

from advance_screening.native_compute_bridge import NativeBridgeServer
from advance_screening.native_compute_state import NativeComputeState
from advance_screening.native_weights import CHUNK_BYTES, import_model, record


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    raw = b"GGUF" + b"f" * (CHUNK_BYTES + 137)
    model = {
        "repository": "Qwen/software-fixture",
        "revision": "fixed-fixture",
        "file": "fixture.gguf",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    source = tmp_path / "original.gguf"
    source.write_bytes(raw)
    docker = tmp_path / "docker"
    docker.mkdir(mode=0o700)
    import_model(model, docker / "weights", source)
    weights = record(docker / "weights", docker / "base-model.json", model)
    state = NativeComputeState(
        docker,
        installation_id="cache-test",
        node_id=str(uuid4()),
        model_digest=model["sha256"],
        engine_digest="b" * 64,
        backend_port=18189,
        weights=weights,
    )
    server = NativeBridgeServer(("127.0.0.1", 0), state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = artifacts.owner_root(tmp_path / "host")
    key = root / "api.key"
    key.write_text("z" * 64)
    key.chmod(0o600)
    target = root / "weights/fixture.gguf"
    config = {
        "owner": "advance-screening",
        "host": {"system": "Darwin"},
        "selection": {"backend": "metal"},
        "model_digest": model["sha256"],
        "binary_digest": "b" * 64,
        "api_key": str(key),
        "port": 18189,
        "model": str(target),
        "model_identity": model,
    }
    artifacts.save(
        root / "native-compute.json",
        {
            **state.expected,
            "bridge_port": server.server_port,
            "token": (state.directory / "bridge.key").read_text(),
            "training_profile": None,
        },
    )
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    client = bridge.Client(root, config, str(uuid4()))
    try:
        yield dict(client=client, root=root, target=target, raw=raw, source=source)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_missing_cache_restores_without_an_active_model_publisher(
    cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    request = cache["client"].request

    def observe(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(path)
        return request(method, path, *args, **kwargs)

    monkeypatch.setattr(cache["client"], "request", observe)
    pulses: list[bool] = []
    assert (
        cache["client"].restore_model(pulse=lambda: pulses.append(True))
        == cache["target"]
    )
    assert cache["target"].read_bytes() == cache["raw"] == cache["source"].read_bytes()
    assert pulses and len([p for p in calls if "/chunks/" in p]) == 2
    calls.clear()
    cache["client"].restore_model()
    assert not any("/chunks/" in p for p in calls)


def test_interrupted_cache_resumes_exact_bytes(
    cache: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    request = cache["client"].request
    calls: list[str] = []
    failed = [False]

    def interrupted(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(path)
        if path.endswith("/chunks/" + str(CHUNK_BYTES)) and not failed[0]:
            failed[0] = True
            raise ValueError("ASC_NATIVE_BRIDGE_UNAVAILABLE")
        return request(method, path, *args, **kwargs)

    monkeypatch.setattr(cache["client"], "request", interrupted)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        cache["client"].restore_model()
    assert not cache["target"].exists()
    calls.clear()
    cache["client"].restore_model()
    assert cache["target"].read_bytes() == cache["raw"]
    assert "/v1/native/model/chunks/0" not in calls


def test_unknown_partial_and_wrong_published_cache_are_not_overwritten(
    cache: dict[str, Any],
) -> None:
    target = cache["target"]
    target.parent.mkdir()
    partial = target.with_name(target.name + ".native-cache-partial")
    partial.write_bytes(b"unknown")
    with pytest.raises(ValueError, match="UNKNOWN_MODEL_PARTIAL"):
        cache["client"].restore_model()
    assert partial.read_bytes() == b"unknown"
    target.write_bytes(b"wrong published cache")
    with pytest.raises(ValueError, match="MODEL_CACHE_CHANGED"):
        cache["client"].restore_model()
    assert target.read_bytes() == b"wrong published cache"
