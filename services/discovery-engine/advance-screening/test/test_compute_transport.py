"""A remote endpoint must not weaken the existing model identity gates."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from advance_screening import compute_transport, qwen
from advance_screening.compute_runtime import peer_allowed, runtime_state
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.trainer import Trainer


def descriptor(**changes: object) -> dict[str, object]:
    return {
        "owner": "advance-screening",
        "transport": "https-mtls",
        "installation_id": "own-installation",
        "model_digest": "model",
        "url": "https://gpu.example.test:18190",
        **changes,
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://gpu.example.test",
        "https://user:password@gpu.example.test",
        "https://gpu.example.test/proxy",
        "https://gpu.example.test?token=private",
        "https://gpu.example.test#fragment",
        "https://gpu.example.test:0",
        "https://gpu.example.test:65536",
        "https://gpu.example.test\n",
        "//gpu.example.test",
    ],
)
def test_remote_origin_is_not_an_arbitrary_proxy(url: str) -> None:
    with pytest.raises(ModelUnavailable, match="REMOTE_DESCRIPTOR_INVALID"):
        compute_transport.origin(descriptor(url=url))


def test_remote_requires_an_explicit_owned_installation() -> None:
    assert compute_transport.origin(descriptor()) == ("gpu.example.test", 18190)
    for changes in ({"owner": "other"}, {"installation_id": ""}):
        with pytest.raises(ModelUnavailable):
            compute_transport.origin(descriptor(**changes))


def test_remote_connection_uses_hostname_verification_and_client_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("ca.crt", "client.crt", "client.key"):
        (tmp_path / name).write_text("software-fixture-not-a-credential")
    context = Mock()
    factory = Mock(return_value=context)
    connect = Mock()
    monkeypatch.setattr(compute_transport.ssl, "create_default_context", factory)
    monkeypatch.setattr(compute_transport.http.client, "HTTPSConnection", connect)
    compute_transport.connection(tmp_path, descriptor(), 25)
    factory.assert_called_once_with(cafile=str(tmp_path / "ca.crt"))
    context.load_cert_chain.assert_called_once_with(
        str(tmp_path / "client.crt"), str(tmp_path / "client.key")
    )
    connect.assert_called_once_with(
        "gpu.example.test", 18190, context=context, timeout=25
    )
    assert context.minimum_version == compute_transport.ssl.TLSVersion.TLSv1_2


def test_missing_credentials_do_not_fall_back_to_plaintext(tmp_path: Path) -> None:
    with pytest.raises(ModelUnavailable, match="REMOTE_CREDENTIALS_INVALID"):
        compute_transport.connection(tmp_path, descriptor(), 25)


def test_same_issuer_does_not_authorize_a_different_installation() -> None:
    own = "spiffe://drp.local/advance-screening/control/own-installation"
    assert peer_allowed({"subjectAltName": [("URI", own)]}, "own-installation")
    assert not peer_allowed({"subjectAltName": [("URI", own)]}, "different")
    assert not peer_allowed({"subjectAltName": [("DNS", own)]}, "own-installation")
    assert not peer_allowed(
        {"subjectAltName": [("URI", own), ("URI", own + "-other")]},
        "own-installation",
    )


def test_status_preserves_engine_time_not_proxy_time(tmp_path: Path) -> None:
    state = {"owner": "advance-screening", "updated_at": "2020-01-01T00:00:00+00:00"}
    (tmp_path / "status.json").write_text(json.dumps(state))
    assert runtime_state(tmp_path, "own-installation") == {
        **state,
        "installation_id": "own-installation",
    }


@pytest.mark.parametrize("wrong", ["installation", "model", "engine", "adapter", "age"])
def test_remote_readiness_keeps_all_identity_and_freshness_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    (tmp_path / "connection.json").write_text(json.dumps(descriptor()))
    client = qwen.ModelClient(tmp_path, "model")
    client.expected_adapter = "adapter"
    state = {
        "owner": "advance-screening",
        "installation_id": "own-installation",
        "model_digest": "model",
        "engine_digest": "engine",
        "adapter_digest": "adapter",
        "state": "READY",
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if wrong == "age":
        state["updated_at"] = (datetime.now(UTC) - timedelta(seconds=45)).isoformat()
    else:
        state[
            {
                "installation": "installation_id",
                "model": "model_digest",
                "engine": "engine_digest",
                "adapter": "adapter_digest",
            }[wrong]
        ] = "different"
    monkeypatch.setattr(client, "_request", Mock(return_value=state))
    with pytest.raises(ModelUnavailable):
        client.host_status("engine")


def test_remote_readiness_does_not_require_a_shared_status_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "connection.json").write_text(json.dumps(descriptor()))
    client = qwen.ModelClient(tmp_path, "model")
    monkeypatch.setattr(
        client,
        "_request",
        Mock(
            return_value={
                "owner": "advance-screening",
                "installation_id": "own-installation",
                "model_digest": "model",
                "engine_digest": "engine",
                "state": "READY",
                "updated_at": datetime.now(UTC).isoformat(),
            }
        ),
    )
    client.host_status("engine")
    assert not (tmp_path / "status.json").exists()


def test_remote_inference_does_not_silently_send_training_to_a_local_mac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "connection.json").write_text(json.dumps(descriptor()))
    monkeypatch.setenv("AELEV_ASC_QWEN_ROOT", str(tmp_path))
    repository = Mock()
    connection = MagicMock()
    connection.execute.return_value.scalars.return_value.all.return_value = []
    repository.engine.connect.return_value = connection
    connection.__enter__.return_value = connection
    trainer = Trainer(repository)
    with pytest.raises(ValueError, match="REMOTE_CREDENTIALS_INVALID"):
        trainer.configured_cycle()
    assert not (tmp_path / "requests").exists()
