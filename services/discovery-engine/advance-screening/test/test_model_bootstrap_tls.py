"""Unbound native compute exposes only pinned metadata through real mTLS."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from test_compute_mtls import remote
from test_native_weights import model

from advance_screening.compute_runtime import ComputeServer
from advance_screening.installation_pki import atomic, leaf
from advance_screening.native_compute_state import NativeComputeState
from advance_screening.native_weights import import_model, record
from advance_screening.qwen import ModelClient
from advance_screening.qwen_failures import QwenFailure

_REGISTERED = remote


@pytest.fixture
def native(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> tuple[ModelClient, ComputeServer, Path]:
    client, server, issuer = remote
    raw = b"GGUFimmutable bootstrap software fixture"
    metadata = model(raw)
    source = server.root / "source.gguf"
    source.write_bytes(raw)
    directory = server.root / "weights"
    import_model(metadata, directory, source)
    weights = record(directory, server.root / "weights.json", metadata)
    server.native = NativeComputeState(
        server.root,
        installation_id=server.installation_id,
        node_id=str(uuid4()),
        model_digest=metadata["sha256"],
        engine_digest="e" * 64,
        backend_port=18189,
        weights=weights,
    )
    return client, server, issuer


def test_unbound_compute_metadata_is_not_ready_and_contains_no_credentials(
    native: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, server, _ = native
    result = client.request("/v1/runtime/bootstrap")
    assert result["runtime_ready"] is result["inference_requested"] is False
    assert server.native is not None and server.native.weights is not None
    assert result == {
        **server.native.expected,
        "weights": server.native.weights.info()["model"],
        "observed_at": result["observed_at"],
        "runtime_ready": False,
        "inference_requested": False,
    }
    assert not (server.root / "native/binding.json").exists()
    assert not (server.root / "native/status-head.json").exists()
    with pytest.raises(QwenFailure):
        client.request("/v1/runtime/status")


def test_corrupt_weights_do_not_receive_bootstrap_proof(
    native: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, server, _ = native
    assert server.native is not None and server.native.weights is not None
    metadata = server.native.weights.info()["model"]
    (server.root / "weights" / metadata["file"]).write_bytes(b"GGUFcorrupt")
    with pytest.raises(QwenFailure):
        client.request("/v1/runtime/bootstrap")


def test_non_native_runtime_has_no_bootstrap_proof(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, _, _ = remote
    with pytest.raises(QwenFailure):
        client.request("/v1/runtime/bootstrap")


def test_other_installation_cannot_read_bootstrap(
    native: tuple[ModelClient, ComputeServer, Path], tmp_path: Path
) -> None:
    client, _, issuer = native
    other = tmp_path / "other"
    leaf(
        other,
        issuer,
        name="client",
        uri="spiffe://drp.local/advance-screening/control/other",
    )
    for name in ("client.crt", "client.key"):
        atomic(client.root / name, (other / name).read_bytes())
    with pytest.raises(QwenFailure, match="AUTH_REJECTED"):
        client.request("/v1/runtime/bootstrap")
